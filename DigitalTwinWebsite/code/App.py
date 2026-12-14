from flask import Flask, request, session, render_template, make_response, jsonify, url_for, send_file, send_from_directory, abort, g
import os
import argparse
import logging
from dotenv import load_dotenv
import tomli
from flask_cors import CORS
from services.project_service import ProjectService, is_safe_path_component
from services.account_service import AccountService
from services.logger_service import LoggerService
from tools import tools
from repository.mongo_repository import MongoRepository
from email.header import decode_header
from urllib.parse import quote
import unicodedata
from werkzeug.middleware.proxy_fix import ProxyFix
from itsdangerous import BadSignature, SignatureExpired

# region: Arg parser and environment setup
IS_LOCAL = False # default to production mode, can be overridden by --local flag

if __name__ == "__main__":
    # Parse command-line arguments only when run directly (not with Gunicorn)
    parser = argparse.ArgumentParser(description='Digital Twin Server')
    parser.add_argument('--local', action='store_true', default=False, help='Run in local mode (loads .env.local)')
    parser.add_argument('--host', type=str, default='0.0.0.0', help='Host to bind to (default: 0.0.0.0)')
    parser.add_argument('--port', type=int, default=5000, help='Port to bind to (default: 5000)')
    parser.add_argument('--debug', action='store_true', default=True, help='Run in debug mode (default: True)')
    args = parser.parse_args()

    IS_LOCAL = args.local # set by --local argument

    # Use local host if --local flag is set
    host = '127.0.0.1' if IS_LOCAL else args.host

# Determine environment - use env var when run by Gunicorn, default to production
env_file = "../../.env.local" if IS_LOCAL else "../../.env"
load_dotenv(dotenv_path=env_file)

# endregion

app = Flask(__name__)

# BEHIND_NGINX=1: the nginx container of docker-compose.yml is in front (nginx/conf.d/default.conf).
# Then the request's client address and scheme come from its X-Forwarded-* headers (so links built with
# url_for(_external=True) are https), and project files are sent by nginx after Flask has checked the request.
BEHIND_NGINX = os.getenv("BEHIND_NGINX") == "1"
if BEHIND_NGINX:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
# CORS configuration - production allows only the deployment origin;
# local dev (FLASK_ENV=local in .env.local) also allows localhost clients (web test client, Unity Build and Run) on any port
CORS_ORIGINS = ["https://dtwin.rqa.cz"]
if os.getenv("FLASK_ENV") == "local":
    CORS_ORIGINS.append(r"http://(localhost|127\.0\.0\.1):\d+$")  # anchored: flask-cors uses re.match
CORS(app, origins=CORS_ORIGINS, supports_credentials=True)
app.secret_key = os.getenv("SECRET_KEY")

config_path = os.path.join(os.path.dirname(__file__), "../conf.toml")
with open(config_path, "rb") as file:
    config = tomli.load(file)


# Configure logging through LoggerService
LoggerService.configure_app_logger(app)
LoggerService.log_startup_info()

# Requests that change a user's data or hand it out, logged as security events with their result (LOG_SECURITY_EVENTS).
# None: the route logs its own events.
SECURITY_EVENTS = {
    "login": None,
    "register": None,
    "logout": None,
    "create_project": "project_create",
    "edit_project_name": "project_rename",
    "edit_project": "project_edit",
    "duplicate_project": "project_duplicate",
    "delete_project": "project_delete",
    "upload_editor_data": "project_save",
    "upload_model_files": "model_upload",
    "upload_image_files": "image_upload",
    "upload_preview_image": "preview_upload",
    "upload_survey_data": "survey_save",
    "upload_survey_response": "survey_response",
    "record_viewer_visit": "viewer_visit",
    "download_survey_responses": "survey_responses_download",
    "export_survey_csv": "survey_responses_export",
}
# First, so the other before_request hooks log with the request ID
LoggerService.register_request_hooks(app, SECURITY_EVENTS)

# Request values that become folder or file names on disk, and what a valid one is. A crafted value ("../..", "a/b")
# could otherwise point outside the projects folder. Checked for every route here; the services check again.
PATH_PARAMS = {
    "project_name": ProjectService.is_valid_project_name,
    "oldProjectName": ProjectService.is_valid_project_name,
    "newProjectName": ProjectService.is_valid_project_name,
    "projectName": ProjectService.is_valid_project_name,
    "asset_hash": ProjectService.is_valid_asset_id,
    "file_name": is_safe_path_component,
}


@app.before_request
def drop_invalid_session_cookie():
    """
    Flask ignores a session cookie it can't verify without a word: one signed with another server's SECRET_KEY (a
    client that was logged in to a different test server), an edited one, or one older than the session lifetime.
    Logged as a security event, and deleted with the response so the client stops sending it.
    """
    cookie = request.cookies.get(app.config["SESSION_COOKIE_NAME"])
    serializer = app.session_interface.get_signing_serializer(app) if cookie else None
    if serializer is None:
        return
    try:
        serializer.loads(cookie, max_age=int(app.permanent_session_lifetime.total_seconds()))
    except SignatureExpired:
        LoggerService.security("invalid_session_cookie", level=logging.WARNING, reason="expired")
        session.modified = True
    except BadSignature:
        LoggerService.security("invalid_session_cookie", level=logging.WARNING, reason="bad_signature")
        session.modified = True


@app.before_request
def reject_unsafe_path_params():
    for key, is_valid in PATH_PARAMS.items():
        for source in (request.args, request.form):
            for value in source.getlist(key):
                # Missing or empty values are left to the routes (/download_image_files sends an unused, sometimes empty file_name)
                if value and not is_valid(value):
                    LoggerService.security("invalid_parameter", level=logging.WARNING, method=request.method,
                                           path=request.path, parameter=key, value=value)
                    return make_response(jsonify({'message': f'Invalid {key}', 'code': 'BAD_REQUEST'}), 400)

repo = MongoRepository(uri=os.getenv("MONGO_URI"), database_name=config["database"]["database_name"])
account_service = AccountService(repo)
ProjectService.set_repository(repo)


@app.route("/healthz")
def healthz():
    # For the Docker HEALTHCHECK: answers when gunicorn and Flask do, without touching MongoDB or the WebGL build
    return "ok", 200


@app.route("/")
@app.route("/home")
def home():
    return send_from_directory("static/Unity/EditorBuild", "index.html")
    # return render_template("clean_page.html")

# Serve static files from EditorBuild directory (Build/, FileBrowser/, etc.)
@app.route('/Build/<path:filename>')
def serve_build_files(filename):
    return send_from_directory("static/Unity/EditorBuild/Build", filename)

@app.route('/FileBrowser/<path:filename>')
def serve_filebrowser_files(filename):
    return send_from_directory("static/Unity/EditorBuild/FileBrowser", filename)

@app.route('/StreamingAssets/<path:filename>')
def serve_streaming_assets(filename):
    return send_from_directory("static/Unity/EditorBuild/StreamingAssets", filename)

@app.route('/TemplateData/<path:filename>')
def serve_template_data(filename):
    return send_from_directory("static/Unity/EditorBuild/TemplateData", filename)

def send_project_file(directory, filename, as_attachment=False):
    """
    Sends a file from the projects folder. Behind nginx only the headers come from here: X-Accel-Redirect tells
    nginx which file to send (location /_protected/projects/), so a long download doesn't hold a gunicorn thread.
    """
    if not BEHIND_NGINX:
        return send_from_directory(directory, filename, as_attachment=as_attachment)

    path = os.path.realpath(os.path.join(directory, filename))
    root = os.path.realpath(ProjectService.projects_root)
    if os.path.commonpath([path, root]) != root or not os.path.isfile(path):
        abort(404)

    relative = os.path.relpath(path, root).replace(os.sep, "/")
    response = make_response("")
    # Headers are Latin-1, so the path is percent-encoded; nginx decodes it
    response.headers["X-Accel-Redirect"] = "/_protected/projects/" + quote(relative)
    # nginx takes the type from the file name
    response.headers.pop("Content-Type", None)
    if as_attachment:
        # Like send_from_directory: an ASCII fallback plus the UTF-8 name (Czech file names)
        try:
            filename.encode("ascii")
            response.headers.set("Content-Disposition", "attachment", filename=filename)
        except UnicodeEncodeError:
            ascii_name = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode("ascii")
            response.headers.set("Content-Disposition", "attachment", filename=ascii_name,
                                 **{"filename*": "UTF-8''" + quote(filename, safe="!#$&+^`|")})
    return response

def get_current_user_id():
    user_id = session.get('logged_in_id')
    return user_id


@app.route('/upload_editor_data', methods=['POST'])
def upload_editor_data():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    project_name = request.form.get("project_name")
    received_data = request.form.get("myData")

    service_response, service_data = ProjectService.upload_editor_data(project_name, received_data, user_id=user_id)

    if service_response == 200:
        data = {'message': config["server_responses"]["success"], 'code': 'SUCCESS'}
        return make_response(jsonify(data), 201)
    else:
        return try_response_error_codes(service_response)

@app.route('/upload_survey_data', methods=['POST'])
def upload_survey_data():
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"message": "Unauthorized"}), 401

    project_name = request.form.get("project_name")
    received_data = request.form.get("survey_data")

    status, msg = ProjectService.upload_survey_data(project_name, received_data, user_id=user_id)
    return jsonify({"message": msg}), status


@app.route('/upload_model_files', methods=['POST'])
def upload_model_files():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    project_name = request.form.get("project_name")
    asset_hash = request.form.get("asset_hash")

    LoggerService.debug_data(f"Model upload for project {project_name!r}, asset {asset_hash}: "
                             f"files {list(request.files.keys())}, {request.content_length} bytes")

    service_response, service_data = ProjectService.upload_model(project_name, asset_hash, request.files, user_id=user_id)

    if service_response == 201:
        data = {'message': config["server_responses"]["success"], 'code': 'SUCCESS'}
        return make_response(jsonify(data), 201)
    else:
        return try_response_error_codes(service_response)

@app.route('/upload_image_files', methods=['POST'])
def upload_image_files():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    project_name = request.form.get('project_name')
    asset_hash = request.form.get('asset_hash')
    files = request.files

    LoggerService.debug_data(f"Image upload for project {project_name!r}, asset {asset_hash}: "
                             f"files {list(files.keys())}, {request.content_length} bytes")

    status, _ = ProjectService.upload_image(project_name, asset_hash, files, user_id=user_id)

    if status == 201:
        return make_response(jsonify({'message': 'Images uploaded successfully'}), 201)
    else:
        return try_response_error_codes(status)

@app.route('/download_image_files', methods=['GET'])
def download_image_files():
    project_name = request.args.get('project_name')
    asset_hash = request.args.get('asset_hash')
    # file_name is sent by Unity, but we'll find it in the hash folder

    status, result = ProjectService.download_image(project_name, asset_hash)

    if status == 200:
        directory, filename = result
        response = send_project_file(directory, filename)
        # A turned image keeps its ID and URL, so the browser has to check for a newer file
        response.headers['Cache-Control'] = 'no-cache'
        return response
    else:
        return try_response_error_codes(status)

@app.route('/upload_preview_image', methods=['POST'])
def upload_preview_image():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    project_name = request.form.get('project_name')

    if project_name:
        try:
            project_name = project_name.encode('latin1').decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass  # Already perfectly decoded

    if 'file' not in request.files:
        return make_response(jsonify({'message': 'No file part in the request'}), 400)

    file = request.files['file']

    status, message = ProjectService.upload_preview_image(project_name, file, user_id=user_id)

    if status == 201:
        return make_response(jsonify({'message': 'Preview image uploaded successfully'}), 201)
    else:
        return try_response_error_codes(status)


@app.route('/download_preview_image', methods=['GET'])
def download_preview_image():
    project_name = request.args.get('project_name')

    status, result = ProjectService.download_preview_image(project_name)

    if status == 200:
        directory, filename = result
        return send_project_file(directory, filename)
    else:
        return try_response_error_codes(status)

@app.route("/download")
def download():
    project_name = (request.args.get('project_name') or '').strip()
    if not project_name:
        return try_response_error_codes(400)

    service_response, service_data = ProjectService.download_data(project_name)

    if service_response == 200:
        return make_response(service_data, 200)
    else:
        return try_response_error_codes(service_response)

@app.route("/download_survey_data")
def download_survey_data():
    '''
    project_name = request.args.get('project_name').strip()

    service_response, service_data = ProjectService.download_survey_data(project_name)

    if service_response == 200:
        data = service_data
        return make_response(data, 200)
    else:
        try_response_error_codes(service_response)
    '''
    project_name = (request.args.get('project_name') or '').strip()
    if not project_name:
        return try_response_error_codes(400)
    status, data = ProjectService.download_survey_data(project_name)
    if status == 200:
        return jsonify(data), 200
    return jsonify({"error": "Not found"}), status

@app.route('/upload_survey_response', methods=['POST'])
def upload_survey_response():
    project_name = request.form.get("project_name")
    received_data = request.form.get("response_data")

    if not project_name or not received_data:
        return jsonify({"message": "Missing project_name or response_data"}), 400

    status, msg = ProjectService.upload_survey_response(project_name, received_data)
    return jsonify({"message": msg}), status

@app.route('/record_viewer_visit', methods=['POST'])
def record_viewer_visit():
    project_name = (request.form.get("project_name") or "").strip()
    if not project_name:
        return jsonify({"message": "Missing project_name"}), 400
    first_visit = (request.form.get("first_visit") or "").strip().lower() == "true"

    status, counted = ProjectService.record_viewer_visit(project_name, first_visit, user_id=get_current_user_id())
    return jsonify({"counted": counted}), status

@app.route('/download_survey_responses', methods=['GET'])
def download_survey_responses():
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"message": "Unauthorized"}), 401

    project_name = request.args.get('project_name')
    if not project_name:
        return jsonify({"message": "Missing project_name"}), 400

    project_name = project_name.strip()
    status, data = ProjectService.download_survey_responses(project_name, user_id=user_id)
    if status == 200:
        return jsonify(data), 200
    elif status == 403:
        return jsonify({"message": "Forbidden - You do not own this project"}), 403
    return jsonify({"error": "Not found"}), status

@app.route('/export_survey_csv', methods=['GET'])
def export_survey_csv():
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"message": "Unauthorized"}), 401

    project_name = request.args.get('project_name')
    if not project_name:
        return jsonify({"message": "Missing project_name"}), 400

    project_name = project_name.strip()
    status, csv_data = ProjectService.export_survey_responses_csv(project_name, user_id=user_id)

    if status == 200:
        response = make_response(csv_data)
        response.headers["Content-Disposition"] = f"attachment; filename=odpovedi_{project_name}.csv"
        response.headers["Content-Type"] = "text/csv; charset=utf-8"
        return response
    elif status == 403:
        return jsonify({"message": "Forbidden - You do not own this project"}), 403
    elif status == 404:
        return jsonify({"message": "Pro tento projekt nebyly nalezeny žádné odpovědi."}), 404
    else:
        return jsonify({"error": csv_data}), status

@app.route("/downloadModels")
def downloadModels():
    project_name = (request.args.get('project_name') or '').strip()
    asset_hash = (request.args.get('asset_hash') or '').strip()
    file_name = (request.args.get('file_name') or '').strip()
    if not project_name or not asset_hash or not file_name:
        return try_response_error_codes(400)

    service_response, service_data = ProjectService.download_models(
        project_name, asset_hash, file_name
    )

    if service_response == 200:
        return send_project_file(service_data[0], service_data[1], as_attachment=True)
    else:
        return try_response_error_codes(service_response)


@app.route('/list_model_files', methods=['GET'])
def list_model_files():
    project_name = request.args.get("project_name")
    asset_hash = request.args.get("asset_hash")

    if not project_name or not asset_hash:
        return make_response({"message": "Missing parameters"}, 400)

    if not ProjectService.is_valid_asset_id(asset_hash):
        return make_response({"message": "Asset not found"}, 404)

    try:
        # Listing doesn't create anything: this is a GET anyone can send
        project = ProjectService.load_project(project_name)
        asset_dir = os.path.join(project.models_dir, asset_hash)

        if not os.path.exists(asset_dir):
            return make_response({"message": "Asset not found"}, 404)

        files = [
            f for f in os.listdir(asset_dir)
            if os.path.isfile(os.path.join(asset_dir, f))
        ]

        return jsonify({ "items": files }), 200

    except FileNotFoundError:
        return make_response({"message": "Project not found"}, 404)
    except Exception:
        LoggerService.exception(f"Listing model files of {project_name!r}, asset {asset_hash} failed")
        return make_response({"message": "Server error"}, 500)



@app.route('/createProject', methods=['POST'])
def create_project():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    project_name = request.form.get("project_name")
    project_id = request.form.get('project_id')

    service_response, service_data = ProjectService.create_project_with_data(project_name, project_id, owner=user_id)

    if service_response == 201:
        data = {'message': 'Project created', 'code': 'SUCCESS'}
        return make_response(jsonify(data), 201)
    else:
        return try_response_error_codes(service_response)


@app.route('/editProjectName', methods=['POST'])
def edit_project_name():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    old_name = request.form.get("oldProjectName")
    new_name = request.form.get("newProjectName")

    service_response, service_data = ProjectService.edit_project_name(old_name, new_name, user_id=user_id)

    if service_response == 200:
        data = {'message': 'Project name updated', 'code': 'SUCCESS'}
        return make_response(jsonify(data), 200)
    else:
        return try_response_error_codes(service_response)

@app.route('/editProject', methods=['POST'])
def edit_project():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    LoggerService.debug_data("Edit project: " + ", ".join(
        f"{key}={request.form.get(key)!r}"
        for key in ("oldProjectName", "projectName", "projectDescription", "projectImageID")))
    # The current name of the project folder used to look it up
    old_name = request.form.get("oldProjectName")

    # The new values to update
    new_name = request.form.get("projectName")
    new_description = request.form.get("projectDescription")
    new_image_id = request.form.get("projectImageID")

    if not old_name or not new_name:
        return make_response(jsonify({'message': 'Missing required project names', 'code': 'BAD_REQUEST'}), 400)

    # Call the updated service method passing all fields
    service_response, _ = ProjectService.edit_project_metadata(
        old_name=old_name,
        new_name=new_name,
        description=new_description,
        image_id=new_image_id,
        user_id=user_id
    )

    if service_response == 200:
        data = {'message': 'Project updated successfully', 'code': 'SUCCESS'}
        return make_response(jsonify(data), 200)
    else:
        return try_response_error_codes(service_response)


@app.route('/duplicate_project', methods=['POST'])
def duplicate_project():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    old_name = request.form.get("project_name")
    new_name = old_name+" -copy"

    service_response, service_data = ProjectService.duplicate_project(old_name, new_name, user_id=user_id)

    if service_response == 201:
        data = {'message': 'Project duplicated successfully', 'code': 'SUCCESS'}
        return make_response(jsonify(data), 201)
    else:
        return try_response_error_codes(service_response)


@app.route('/deleteProject', methods=['DELETE'])
def delete_project():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    project_name = request.form.get("project_name")

    service_response, service_data = ProjectService.delete_project(project_name, user_id=user_id)

    if service_response == 200:
        data = {'message': 'Project deleted successfully', 'code': 'SUCCESS'}
        return make_response(jsonify(data), 200)
    else:
        return try_response_error_codes(service_response)


@app.route('/getAllProjects', methods=['GET'])
def get_all_projects():
    user_id = get_current_user_id()
    if not user_id:
        return try_response_error_codes(401)

    service_response, service_data = ProjectService.get_all_projects(owner_id=user_id)
    LoggerService.debug_data(f"Projects of the user: {service_data}")

    if service_response == 200:
        data = {'projects': service_data, 'code': 'SUCCESS'}
        # 200, not 201 (nothing is created). The Unity editor takes any 2xx as success (UnityWebRequest.Result.Success).
        return make_response(jsonify(data), 200)
    else:
        return try_response_error_codes(service_response)


@app.route('/generate_iframe', methods=['GET'])
def generate_iframe():
    project_name = (request.args.get('project_name') or '').strip()
    if not project_name:
        return try_response_error_codes(400)

    service_response, service_data = tools.generate_iframe(project_name)

    if service_response == 200:
        return make_response(jsonify({'iframe_code': service_data, 'message': 'Iframe generated successfully', 'code': 'SUCCESS'}), 200)
    else:
        return try_response_error_codes(service_response)


@app.route("/login", methods=["GET","POST"])
def login():
    name = request.form.get("username")
    password = request.form.get("password")

    g = session.get('logged_in_id')

    if g:
        # The cookie is signed, but the user it names may be gone (users recreated or restored under new IDs)
        session_status = account_service.check_session_user(g)
        if session_status == 200:
            return make_response(jsonify({'message': 'Already logged in', 'code': 'SUCCESS', 'user_id': str(g)}), 200)
        if session_status == 500:
            return try_response_error_codes(500)
        LoggerService.security("session_unknown_user", level=logging.WARNING, user=str(g))
        session.pop('logged_in_id', None)
        g = None

    service_response, service_data = account_service.try_login(g, name, password)
    if service_response == 201:
        LoggerService.security("login", result="ok", username=name, user=service_data)
    else:
        if service_response != 401:
            result = "error"
        elif not name:
            # Nothing typed: a client trying its stored session, which isn't valid here (see invalid_session_cookie)
            result = "no_credentials"
        else:
            result = "wrong_credentials"
        LoggerService.security("login", level=logging.WARNING, username=name, status=service_response, result=result)

    if service_response == 201:
        session['logged_in_id'] = service_data
        data = {'message': 'Logged in sucessfuly', 'code': 'SUCCESS', 'user_id': service_data}
        return make_response(jsonify(data), 201)
    else:
        return try_response_error_codes(service_response)


@app.route("/logout", methods=["POST"])
def logout():
    LoggerService.security("logout")
    session.pop('logged_in_id', None)
    return make_response(jsonify({'message': 'Logged out successfully', 'code': 'SUCCESS'}), 200)


@app.route("/register", methods=["GET", "POST"])
def register():
    username = request.form.get("username")
    password = request.form.get("password")
    service_response, service_data = account_service.try_register(username, password)
    result = {201: "ok", 409: "name_taken"}.get(service_response, "error")
    LoggerService.security("register", level=logging.INFO if result == "ok" else logging.WARNING,
                           result=result, username=username, status=service_response)

    if service_response == 201:
        data = {'message': 'Registered sucessfuly', 'code': 'SUCCESS'}
        return make_response(jsonify(data), 201)
    else:
        return try_response_error_codes(service_response)


def try_response_error_codes(service_response):
    if service_response == 400:
        return abort(400, description="Bad request")
    elif service_response == 401:
        return abort(401, description="Unauthorized - Invalid credentials")
    elif service_response == 403:
        return abort(403, description="Forbidden - You do not have permission for this project")
    elif service_response == 404:
        return abort(404, description=config["server_responses"]["not_found"])
    elif service_response == 409:
        return abort(409, description=config["server_responses"]["conflict"])
    elif service_response == 500:
        return abort(500, description=config["server_responses"]["server_error_message"])

if __name__ == "__main__":
    LoggerService.info(f"Starting server in {'LOCAL' if IS_LOCAL else 'PRODUCTION'} mode")
    LoggerService.info(f"Environment file: {env_file}")
    LoggerService.info(f"Server running on {host}:{args.port} (debug: {args.debug})")

    app.run(host=host, port=args.port, debug=args.debug)
