"""
Load test for the Digital Twin server (the Flask app in DigitalTwinWebsite/code, live at https://dtwin.rqa.cz).

Install:
    pip install locust

Who the simulated users are
---------------------------
ViewerUser (anonymous, the most common visitor)
    Opens a shared project the way the viewer iframe does: the page, optionally the WebGL build, then the project's
    save data, survey, preview image, every model file and every image. Read-only.
EditorUser (needs a test account, --dt-user / --dt-password)
    Logs in and lists its projects, then opens them. Read-only unless --dt-writes is given: then each editor user also
    creates its own throwaway project ("locust_<id>"), saves into it, uploads a small model and downloads it again,
    and deletes the project when it stops.
SurveyRespondent (only with --dt-survey-project)
    Sends survey answers to that project. Every answer is stored in MongoDB and counted in the project's respondents,
    so point it at a test project only.

Runs
----
Web UI (http://localhost:8089), read-only viewers of one project:
    locust -f loadtest/locustfile.py --host https://dtwin.rqa.cz --dt-project "CEMMTECH_rgb"

Headless, saving the results (stats CSVs + HTML report) so they can be compared later:
    locust -f loadtest/locustfile.py --host https://dtwin.rqa.cz --dt-project "CEMMTECH_rgb" ^
        --headless -u 20 -r 2 -t 3m --csv loadtest/results/viewers --html loadtest/results/viewers.html

Only one kind of user (the class names are positional arguments):
    locust -f loadtest/locustfile.py --host https://dtwin.rqa.cz --dt-project "CEMMTECH_rgb" ViewerUser

Editors that write (test account only, their projects are deleted when the users stop):
    set DT_LOCUST_USER=loadtest
    set DT_LOCUST_PASSWORD=...
    locust -f loadtest/locustfile.py --host https://dtwin.rqa.cz --dt-writes EditorUser

Locally: --host http://127.0.0.1:5000 (python App.py --local).

Timing of downloads
-------------------
Locust times a streamed request until the response headers arrive. Model and build files are streamed (so many users
don't hold whole models in memory), and their full download time is recorded as an extra entry named
"<name> [whole body]": that is the number to compare with the end-to-end model load test.
"""

import json
import random
import time
import uuid
from urllib.parse import quote

from locust import HttpUser, between, events, task
from locust.exception import StopUser

# WebGL build the viewer and the editor load (DigitalTwinWebsite/code/static/Unity/EditorBuild)
VIEWER_PAGE = "/static/Unity/EditorBuild/index.html"
BUILD_FILES = [
    "/static/Unity/EditorBuild/Build/EditorBuild.loader.js",
    "/static/Unity/EditorBuild/Build/EditorBuild.framework.js.br",
    "/static/Unity/EditorBuild/Build/EditorBuild.wasm.br",
    "/static/Unity/EditorBuild/Build/EditorBuild.data.br",
]

CHUNK = 256 * 1024

# A unit cube, the model the write-enabled editors upload
CUBE_OBJ = b"""mtllib locust_cube.mtl
o Cube
v -0.5 -0.5 0.5
v 0.5 -0.5 0.5
v -0.5 0.5 0.5
v 0.5 0.5 0.5
v -0.5 0.5 -0.5
v 0.5 0.5 -0.5
v -0.5 -0.5 -0.5
v 0.5 -0.5 -0.5
usemtl Grey
f 1 2 4 3
f 3 4 6 5
f 5 6 8 7
f 7 8 2 1
f 2 8 6 4
f 7 1 3 5
"""
CUBE_MTL = b"""newmtl Grey
Kd 0.6 0.6 0.6
"""


@events.init_command_line_parser.add_listener
def _add_arguments(parser):
    parser.add_argument("--dt-project", type=str, env_var="DT_LOCUST_PROJECT", default="",
                        help="Project the viewers open (its exact name). Without it viewers only load the page.")
    parser.add_argument("--dt-build", action="store_true", env_var="DT_LOCUST_BUILD", default=False,
                        help="Viewers also download the WebGL build (~23 MB each, like a first visit with an empty cache).")
    parser.add_argument("--dt-user", type=str, env_var="DT_LOCUST_USER", default="",
                        help="Test account the editor users log in with.")
    parser.add_argument("--dt-password", type=str, env_var="DT_LOCUST_PASSWORD", default="", is_secret=True,
                        help="Password of the test account.")
    parser.add_argument("--dt-writes", action="store_true", env_var="DT_LOCUST_WRITES", default=False,
                        help="Editor users create, save, upload to and delete their own throwaway projects.")
    parser.add_argument("--dt-survey-project", type=str, env_var="DT_LOCUST_SURVEY_PROJECT", default="",
                        help="Test project the survey respondents answer. Without it there are no respondents.")


@events.test_start.add_listener
def _check_options(environment, **_kwargs):
    options = environment.parsed_options
    if options is None:
        return
    if not options.dt_project:
        print("[locustfile] No --dt-project: viewers only load the page (and the build with --dt-build).")
    if options.dt_writes and not options.dt_user:
        print("[locustfile] --dt-writes needs --dt-user and --dt-password, editor users will stop.")


class DigitalTwinUser(HttpUser):
    abstract = True

    @property
    def options(self):
        return self.environment.parsed_options

    def download(self, path, name, params=None):
        """
        Streams a file to the end and returns its size. Locust's own entry ends at the headers, so the whole
        download is recorded as "<name> [whole body]".
        """
        start = time.perf_counter()
        size = 0
        with self.client.get(path, params=params, name=name, stream=True, catch_response=True) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")
                return None
            try:
                for chunk in response.iter_content(CHUNK):
                    size += len(chunk)
            except Exception as e:  # connection dropped mid-download
                response.failure(f"Download broke off after {size} bytes: {e}")
                return None
            response.success()

        events.request.fire(
            request_type="GET",
            name=f"{name} [whole body]",
            response_time=(time.perf_counter() - start) * 1000,
            response_length=size,
            exception=None,
            context={},
        )
        return size

    def open_project(self, project_name):
        """What the viewer (and the editor, when a project is opened) downloads: data, survey, preview, models, images."""
        with self.client.get("/download", params={"project_name": project_name}, name="/download",
                             catch_response=True) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")
                return
            try:
                save = json.loads(response.text) if response.text.strip() else {}
            except ValueError:
                response.failure("Save data isn't JSON")
                return

        # A project without a survey answers 404, that's not an error
        with self.client.get("/download_survey_data", params={"project_name": project_name},
                             name="/download_survey_data", catch_response=True) as response:
            if response.status_code in (200, 404):
                response.success()

        # A project without a preview answers 404, that's not an error
        with self.client.get("/download_preview_image", params={"project_name": project_name},
                             name="/download_preview_image", catch_response=True) as response:
            if response.status_code in (200, 404):
                response.success()

        for asset in save.get("serializableModelAssets") or []:
            asset_hash = asset.get("fileHash")
            if not asset_hash:
                continue
            with self.client.get("/list_model_files", params={"project_name": project_name, "asset_hash": asset_hash},
                                 name="/list_model_files", catch_response=True) as response:
                if response.status_code != 200:
                    response.failure(f"HTTP {response.status_code}")
                    continue
                files = response.json().get("items", [])
            for file_name in files:
                self.download("/downloadModels", "/downloadModels",
                              params={"project_name": project_name, "asset_hash": asset_hash, "file_name": file_name})

        for image in save.get("serializableTextureAssets") or []:
            image_hash = image.get("fileHash") or image.get("id")
            if image_hash:
                self.download("/download_image_files", "/download_image_files",
                              params={"project_name": project_name, "asset_hash": image_hash})


class ViewerUser(DigitalTwinUser):
    """Someone opening a shared project (the iframe from /generate_iframe)."""
    weight = 8
    wait_time = between(5, 20)

    def on_start(self):
        if self.options.dt_build:
            for path in BUILD_FILES:
                self.download(path, "/static/Unity/EditorBuild/Build/" + path.rsplit("/", 1)[1])

    @task(3)
    def open_shared_project(self):
        project = self.options.dt_project
        page = VIEWER_PAGE
        if project:
            page += f"?viewing='True'&projectName={quote(project)}"
        self.client.get(page, name=VIEWER_PAGE)
        if project:
            self.open_project(project)

    @task(1)
    def iframe_code(self):
        if self.options.dt_project:
            self.client.get("/generate_iframe", params={"project_name": self.options.dt_project}, name="/generate_iframe")


class EditorUser(DigitalTwinUser):
    """A logged-in author. Writes only with --dt-writes, and only into its own throwaway project."""
    weight = 2
    wait_time = between(3, 10)

    test_project = None
    model_hash = None

    def on_start(self):
        if not self.options.dt_user or not self.options.dt_password:
            print("[locustfile] EditorUser needs --dt-user and --dt-password, stopping it.")
            raise StopUser()

        self.client.get("/", name="/ (editor page)")
        with self.client.post("/login", data={"username": self.options.dt_user, "password": self.options.dt_password},
                              name="/login", catch_response=True) as response:
            if response.status_code not in (200, 201):
                response.failure(f"Login failed: HTTP {response.status_code}")
                raise StopUser()

        if self.options.dt_writes:
            self.test_project = f"locust_{uuid.uuid4().hex[:12]}"
            self.model_hash = uuid.uuid4().hex
            with self.client.post("/createProject", data={"project_name": self.test_project, "project_id": str(uuid.uuid4())},
                                  name="/createProject", catch_response=True) as response:
                if response.status_code != 201:
                    response.failure(f"HTTP {response.status_code}")
                    self.test_project = None
                    raise StopUser()

    def on_stop(self):
        if self.test_project:
            self.client.delete("/deleteProject", data={"project_name": self.test_project}, name="/deleteProject")
            self.test_project = None

    def own_projects(self):
        with self.client.get("/getAllProjects", name="/getAllProjects", catch_response=True) as response:
            # The server answers 201 here
            if response.status_code not in (200, 201):
                response.failure(f"HTTP {response.status_code}")
                return []
            response.success()
            return [p.get("projectName") for p in response.json().get("projects", []) if p.get("projectName")]

    @task(3)
    def list_projects(self):
        self.own_projects()

    @task(2)
    def open_own_project(self):
        projects = [p for p in self.own_projects() if not p.startswith("locust_")]
        if projects:
            self.open_project(random.choice(projects))

    @task(4)
    def save_project(self):
        if not self.test_project:
            return
        save = {
            "projectId": "",
            "projectName": self.test_project,
            "projectDescription": "Locust load test",
            "projectImageID": "",
            "serializableModelAssets": [{"fileHash": self.model_hash}],
            "serializableTextureAssets": [],
            "savedAt": time.time(),
        }
        self.client.post("/upload_editor_data", data={"project_name": self.test_project, "myData": json.dumps(save)},
                         name="/upload_editor_data")

    @task(1)
    def upload_and_download_model(self):
        if not self.test_project:
            return
        # The editor sends one file per request (AssetManager.UploadQueuedModels)
        for file_name, data in (("locust_cube.obj", CUBE_OBJ), ("locust_cube.mtl", CUBE_MTL)):
            self.client.post("/upload_model_files",
                             data={"project_name": self.test_project, "asset_hash": self.model_hash},
                             files={"file": (file_name, data, "application/octet-stream")},
                             name="/upload_model_files")
        self.open_project(self.test_project)


class SurveyRespondent(DigitalTwinUser):
    """Someone filling in a project's survey. Only runs with --dt-survey-project (a test project)."""
    weight = 1
    wait_time = between(10, 30)

    def on_start(self):
        if not self.options.dt_survey_project:
            raise StopUser()

    @task
    def answer_survey(self):
        project = self.options.dt_survey_project
        self.client.get("/download_survey_data", params={"project_name": project}, name="/download_survey_data")
        answer = {"respondent": f"locust_{uuid.uuid4().hex[:8]}", "answers": [{"questionId": "locust", "value": "1"}]}
        self.client.post("/upload_survey_response", data={"project_name": project, "response_data": json.dumps(answer)},
                         name="/upload_survey_response")
