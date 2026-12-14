import os
import shutil
import uuid
import json
import re
import datetime
import csv
import io
from email.header import decode_header
from services.logger_service import LoggerService

class ProjectService:

    projects_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'projects'))
    SURVEY_COLLECTION = "surveys"
    SURVEY_RESPONSES_COLLECTION = "survey_responses"
    PROJECT_COLLECTION = "projects"
    repo = None

    @classmethod
    def set_repository(cls, repository):
        cls.repo = repository

    @staticmethod
    def is_valid_project_name(name):
        """A project name is the name of one folder inside projects_root, so it can't point anywhere else."""
        return is_safe_path_component(name, max_bytes=200)

    @staticmethod
    def is_valid_asset_id(asset_id):
        """Model hashes, image IDs and 'PREVIEW' become folder names: letters, digits, '-' and '_' only."""
        return isinstance(asset_id, str) and re.fullmatch(r'[0-9A-Za-z_-]{1,128}', asset_id) is not None

    @staticmethod
    def project_path(name):
        """The project's folder. Raises InvalidNameError for a name that isn't a plain folder name."""
        if not ProjectService.is_valid_project_name(name):
            raise InvalidNameError(f"Invalid project name: {name!r}")
        return os.path.join(ProjectService.projects_root, name)

    @staticmethod
    def get_project_owner(project_name, repo=None):
        r = repo or ProjectService.repo
        if r:
            try:
                doc = r.read_record(ProjectService.PROJECT_COLLECTION, {"projectName": project_name})
                if not doc:
                    doc = r.read_record(ProjectService.PROJECT_COLLECTION, {"name": project_name})
                if doc and doc.get("owner"):
                    return str(doc.get("owner"))
            except Exception as err:
                LoggerService.exception(f"Error checking project owner in Mongo: {err}")

        # Fallback to saveData.txt
        try:
            project_path = ProjectService.project_path(project_name)
            save_path = os.path.join(project_path, "saveData.txt")
            if os.path.exists(save_path):
                with open(save_path, "r", encoding='utf-8') as f:
                    content = f.read().strip()
                    if content:
                        data = json.loads(content)
                        return str(data.get("owner", ""))
        except Exception:
            pass

        return ""

    @staticmethod
    def project_exists(project_name, repo=None):
        """
        True when the name is taken: a project record in Mongo, or a project folder with save data.
        A folder with an empty saveData.txt doesn't count, some GET endpoints (list_model_files) create those.
        """
        r = repo or ProjectService.repo
        if r:
            try:
                if r.read_record(ProjectService.PROJECT_COLLECTION, {"projectName": project_name}) or \
                        r.read_record(ProjectService.PROJECT_COLLECTION, {"name": project_name}):
                    return True
            except Exception as err:
                LoggerService.exception(f"Error checking if project exists in Mongo: {err}")

        save_path = os.path.join(ProjectService.project_path(project_name), "saveData.txt")
        try:
            return os.path.exists(save_path) and os.path.getsize(save_path) > 0
        except OSError:
            return False

    @staticmethod
    def is_project_owner(project_name, user_id, repo=None):
        if not user_id:
            return False
        owner = ProjectService.get_project_owner(project_name, repo=repo)
        return str(owner) == str(user_id)

    @staticmethod
    def upload_image(project_name, asset_hash, files, user_id=None):
        try:
            if user_id and not ProjectService.is_project_owner(project_name, user_id):
                return 403, "Forbidden"

            if not ProjectService.is_valid_image_id(asset_hash):
                return 404, None

            project = ProjectService.load_project(project_name)
            # Create a specific folder for this image hash inside the project
            image_folder = os.path.join(project.project_dir, 'images', asset_hash)
            os.makedirs(image_folder, exist_ok=True)

            uploads = [files[key] for key in files if sanitize_upload_filename(files[key].filename)]
            if uploads:
                # One file per image: a re-upload (a turned image, a fixed file name) replaces the previous file
                for name in os.listdir(image_folder):
                    path = os.path.join(image_folder, name)
                    if os.path.isfile(path):
                        os.remove(path)

            for file in uploads:
                # Save the file into the hash folder
                file.save(os.path.join(image_folder, sanitize_upload_filename(file.filename)))

            return 201, None
        except Exception as e:
            LoggerService.exception(f"Upload Image Error: {e}")
            return 500, None

    @staticmethod
    def is_valid_image_id(asset_hash):
        # Image IDs are content hashes or hex GUIDs; anything else could point outside the images folder
        return ProjectService.is_valid_asset_id(asset_hash)

    @staticmethod
    def download_image(project_name, asset_hash):
        try:
            if not ProjectService.is_valid_image_id(asset_hash):
                return 404, None

            project = ProjectService.load_project(project_name)
            image_folder = os.path.join(project.project_dir, 'images', asset_hash)

            if not os.path.exists(image_folder):
                return 404, None

            # Find the first file in that hash directory
            files = [f for f in os.listdir(image_folder) if os.path.isfile(os.path.join(image_folder, f))]
            if not files:
                return 404, None

            return 200, (image_folder, files[0])
        except FileNotFoundError:  # no such project
            return 404, None
        except Exception as e:
            LoggerService.exception(f"Download Image Error: {e}")
            return 500, None

    @staticmethod
    def upload_preview_image(project_name, file, user_id=None):
        try:
            if user_id and not ProjectService.is_project_owner(project_name, user_id):
                return 403, "Forbidden"

            project = ProjectService.load_project(project_name)
            if not file or file.filename == '':
                return 400, "No valid file provided"

            # Create a dedicated preview folder inside the project
            preview_folder = os.path.join(project.project_dir, 'preview')
            os.makedirs(preview_folder, exist_ok=True)

            # Clean out any old preview images first to ensure only ONE exists
            for f in os.listdir(preview_folder):
                os.remove(os.path.join(preview_folder, f))

            # Save the new preview image
            file.save(os.path.join(preview_folder, sanitize_upload_filename(file.filename)))
            return 201, None
        except Exception as e:
            LoggerService.exception(f"Upload Preview Error: {e}")
            return 500, None

    @staticmethod
    def download_preview_image(project_name):
        try:
            project = ProjectService.load_project(project_name)
            preview_folder = os.path.join(project.project_dir, 'preview')

            if not os.path.exists(preview_folder):
                return 404, None

            files = [f for f in os.listdir(preview_folder) if os.path.isfile(os.path.join(preview_folder, f))]
            if not files:
                return 404, None

            # Returns the folder and the singular preview filename
            return 200, (preview_folder, files[0])
        except FileNotFoundError:  # no such project
            return 404, None
        except Exception as e:
            LoggerService.exception(f"Download Preview Error: {e}")
            return 500, None

    @staticmethod
    def upload_editor_data(name, data, user_id=None):
        try:
            if user_id and not ProjectService.is_project_owner(name, user_id):
                return 403, "Forbidden"

            project = ProjectService.load_project(name)
            file_path = project.get_save_data_path()

            # Preserve owner if missing in data
            existing_owner = ProjectService.get_project_owner(name)
            try:
                json_data = json.loads(data)
                if not json_data.get("owner") and existing_owner:
                    json_data["owner"] = existing_owner
                data_to_write = json.dumps(json_data)
            except Exception:
                data_to_write = data

            with open(file_path, 'w', encoding='utf-8') as file:
                file.write(data_to_write)

            if ProjectService.repo:
                try:
                    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    ProjectService.repo.update_record(
                        ProjectService.PROJECT_COLLECTION,
                        {"projectName": name},
                        {"updated_at": now}
                    )
                except Exception as mongo_err:
                    LoggerService.exception(f"Error updating project in Mongo: {mongo_err}")

            return 200, None
        except Exception as e:
            return 500, None

    @staticmethod
    def upload_model(project_name, asset_hash, files, user_id=None):
        """
        Uploads all files for a specific asset into the project.
        Creates a folder named after asset_hash inside the project's models directory.
        """
        # The hash becomes a folder name, anything but letters, digits, '-' and '_' could point outside the project
        if not ProjectService.is_valid_asset_id(asset_hash):
            return 400, None

        if not files:
            return 400, None

        try:
            if user_id and not ProjectService.is_project_owner(project_name, user_id):
                return 403, "Forbidden"

            # Ensure the project exists
            project = ProjectService.load_project(project_name)
            LoggerService.info(f"Uploading model files for project: {project_name}, asset hash: {asset_hash}, number of files: {len(files)}")

            # Create folder for this asset inside models_dir
            asset_dir = os.path.join(project.models_dir, asset_hash)
            try:
                os.makedirs(asset_dir, exist_ok=True)
            except OSError as makedirs_err:
                LoggerService.exception(
                    f"Failed to create asset directory '{asset_dir}': {makedirs_err!r}"
                )
                return 500, "Failed to create asset directory"

            # Verify the folder actually exists and is a directory we can write to.
            # makedirs(exist_ok=True) can silently "succeed" when the path is
            # blocked by an existing FILE (not a directory) on some platforms,
            # and a read-only/permission-denied parent won't always raise either.
            if not os.path.isdir(asset_dir):
                LoggerService.error(
                    f"Asset directory was not created (path exists but is not a "
                    f"directory, or was removed concurrently): {asset_dir}"
                )
                return 500, "Asset directory not created"

            if not os.access(asset_dir, os.W_OK):
                LoggerService.error(
                    f"Asset directory exists but is not writable: {asset_dir}"
                )
                return 500, "Asset directory not writable"

            LoggerService.info(f"Asset directory created at: {asset_dir}")

            # Save all uploaded files in the asset folder.
            # `files` is a Werkzeug MultiDict: multiple files may share the SAME
            # form-field key (e.g. one field named "file" sent many times).
            # Iterating keys alone would only return the FIRST file per key, so
            # we use getlist(key) to grab every file under each key — otherwise
            # multi-file model uploads (.obj + .mtl + textures) silently lose
            # everything after the first file.
            #
            # NOTE: returning 201 only when at least one file was actually
            # written. Previously this returned 201 even if request.files was
            # empty or every filename was blank, which left an empty asset
            # folder on disk while Unity believed the upload succeeded
            # ("the file isn't saved sometimes" bug).
            saved_files = 0
            LoggerService.info(f"Files to be saved: {list(files.keys())}")
            for key in files:
                for file in files.getlist(key):
                    if not file or file.filename == '':
                        LoggerService.warning(f"Skipping empty file part under key '{key}'")
                        continue
                    safe_name = sanitize_upload_filename(file.filename)
                    if not safe_name:
                        LoggerService.warning(f"Skipping file with empty sanitized name under key '{key}' (raw: {file.filename!r})")
                        continue
                    file_path = os.path.join(asset_dir, safe_name)
                    if not is_path_inside(file_path, asset_dir):
                        LoggerService.warning(f"Skipping file outside the asset folder under key '{key}' (raw: {file.filename!r})")
                        continue
                    # Use save() with a try/except around the write itself so a
                    # single failing write (e.g. disk-full, locked file) doesn't
                    # silently delete the rest of the upload's success state.
                    try:
                        file.save(file_path)
                        saved_files += 1
                        LoggerService.info(f"Saved file: {file_path} ({file.content_length} bytes)")
                    except Exception as write_err:
                        LoggerService.exception(f"Failed to write file {file_path}: {write_err!r}")

            if saved_files == 0:
                # Nothing was actually written — do NOT report success.
                LoggerService.warning(
                    f"Model upload finished with 0 saved files for project '{project_name}', "
                    f"hash '{asset_hash}'. request.files keys were: {list(files.keys())}. "
                    f"Removing empty asset directory."
                )
                try:
                    os.rmdir(asset_dir)
                except OSError:
                    pass
                return 400, "No files were saved"

            return 201, None
        except Exception as e:
            LoggerService.exception(f"Error uploading model files: {e!r}")
            return 500, None

    @staticmethod
    def upload_survey_data(project_name, data, user_id=None, repo=None):
        """Uploads or updates the survey data in MongoDB."""
        try:
            r = repo or ProjectService.repo
            if not r:
                return 500, "Repository not initialized"

            if user_id and not ProjectService.is_project_owner(project_name, user_id, repo=r):
                return 403, "Forbidden"

            # Parse data if it's a string
            if isinstance(data, str):
                json_data = json.loads(data)
            else:
                json_data = data

            # We use project_name as the unique identifier for the survey
            query = {"project_name": project_name}

            # Prepare the document
            survey_document = {
                "project_name": project_name,
                "survey_data": json_data
            }

            # Check if survey contains any questions
            questions = []
            if isinstance(json_data, dict):
                questions = json_data.get("Questions") or json_data.get("questions") or []
            elif isinstance(json_data, list):
                questions = json_data
            has_survey = isinstance(questions, list) and len(questions) > 0

            # Check if it exists to decide between update or create
            existing = r.read_record(ProjectService.SURVEY_COLLECTION, query)

            if existing:
                r.update_record(ProjectService.SURVEY_COLLECTION, query, survey_document)
                res_code, res_msg = 200, "Survey updated"
            else:
                r.create_record(ProjectService.SURVEY_COLLECTION, survey_document)
                res_code, res_msg = 201, "Survey created"

            # Update project document with hasSurvey status
            try:
                proj_res = r.update_record(ProjectService.PROJECT_COLLECTION, {"projectName": project_name}, {"hasSurvey": has_survey})
                if proj_res.get("matched_count", 0) == 0:
                    r.update_record(ProjectService.PROJECT_COLLECTION, {"name": project_name}, {"hasSurvey": has_survey})
            except Exception as proj_err:
                LoggerService.exception(f"Error updating hasSurvey in project doc: {proj_err}")

            return res_code, res_msg

        except json.JSONDecodeError:
            return 400, "Invalid JSON format"
        except Exception as e:
            LoggerService.exception(f"Error saving survey to Mongo: {e}")
            return 500, str(e)

    @staticmethod
    def download_survey_data(project_name, repo=None):
        """Retrieves the survey data from MongoDB."""
        try:
            r = repo or ProjectService.repo
            if not r:
                return 500, None

            query = {"project_name": project_name}
            record = r.read_record(ProjectService.SURVEY_COLLECTION, query)

            if record:
                # MongoDB returns a dict, we return the survey_data part
                # Note: record['_id'] is an ObjectId, so we return the nested survey_data
                return 200, record.get("survey_data")
            else:
                return 404, "Survey not found"
        except Exception as e:
            LoggerService.exception(f"Error fetching survey: {e}")
            return 500, None

    @staticmethod
    def upload_survey_response(project_name, data, repo=None):
        """Uploads a survey response/submission into MongoDB."""
        try:
            r = repo or ProjectService.repo
            if not r:
                return 500, "Repository not initialized"

            if isinstance(data, str):
                json_data = json.loads(data)
            else:
                json_data = data

            timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            response_document = {
                "project_name": project_name,
                "submitted_at": timestamp,
                "response_data": json_data
            }

            r.create_record(ProjectService.SURVEY_RESPONSES_COLLECTION, response_document)

            # Atomically increment respondent count and set hasSurvey to True
            try:
                update_op = {
                    "$inc": {"respondentCount": 1},
                    "$set": {"hasSurvey": True}
                }
                proj_res = r.update_record(ProjectService.PROJECT_COLLECTION, {"projectName": project_name}, update_op)
                if proj_res.get("matched_count", 0) == 0:
                    r.update_record(ProjectService.PROJECT_COLLECTION, {"name": project_name}, update_op)
            except Exception as proj_err:
                LoggerService.exception(f"Error updating respondentCount in project doc: {proj_err}")

            return 201, "Response submitted successfully"
        except json.JSONDecodeError:
            return 400, "Invalid JSON format"
        except Exception as e:
            LoggerService.exception(f"Error saving survey response to Mongo: {e}")
            return 500, str(e)

    @staticmethod
    def record_viewer_visit(project_name, first_visit, user_id=None, repo=None):
        """
        Counts one opening of the project's viewer: visitCount always, uniqueVisitorCount when the
        client says it is its first visit. The owner's own visits are not counted.
        Returns (status, counted).
        """
        r = repo or ProjectService.repo
        if not r:
            return 500, False
        try:
            if not ProjectService.project_exists(project_name, repo=r):
                return 404, False
            if ProjectService.is_project_owner(project_name, user_id, repo=r):
                return 200, False

            inc = {"visitCount": 1}
            if first_visit:
                inc["uniqueVisitorCount"] = 1
            update_op = {"$inc": inc}
            proj_res = r.update_record(ProjectService.PROJECT_COLLECTION, {"projectName": project_name}, update_op)
            if proj_res.get("matched_count", 0) == 0:
                r.update_record(ProjectService.PROJECT_COLLECTION, {"name": project_name}, update_op)
            return 200, True
        except Exception as e:
            LoggerService.exception(f"Error recording viewer visit: {e}")
            return 500, False

    @staticmethod
    def download_survey_responses(project_name, user_id=None, repo=None):
        """Retrieves all survey responses for a project from MongoDB."""
        try:
            r = repo or ProjectService.repo
            if not r:
                return 500, None

            if user_id and not ProjectService.is_project_owner(project_name, user_id, repo=r):
                return 403, None

            query = {"project_name": project_name}
            collection = r.read_all_records(ProjectService.SURVEY_RESPONSES_COLLECTION)
            records = list(collection.find(query))

            for rec in records:
                if "_id" in rec:
                    rec["_id"] = str(rec["_id"])

            return 200, records
        except Exception as e:
            LoggerService.exception(f"Error fetching survey responses: {e}")
            return 500, None

    @staticmethod
    def dereference_unity_json(data):
        """Resolves Unity [SerializeReference] JSON structure into a regular nested Python dict/list."""
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                return data

        if not isinstance(data, dict):
            return data

        ref_ids = {}
        if "references" in data and isinstance(data["references"], dict):
            ref_list = data["references"].get("RefIds", [])
            for item in ref_list:
                if isinstance(item, dict) and "rid" in item:
                    ref_ids[item["rid"]] = item.get("data", {})

        def resolve(node, visited=None):
            if visited is None:
                visited = set()
            if isinstance(node, dict):
                if "rid" in node and len(node) == 1 and node["rid"] in ref_ids:
                    rid = node["rid"]
                    if rid in visited:
                        return {}
                    visited.add(rid)
                    resolved = resolve(ref_ids[rid], visited)
                    visited.remove(rid)
                    return resolved
                return {k: resolve(v, visited) for k, v in node.items()}
            elif isinstance(node, list):
                return [resolve(elem, visited) for elem in node]
            return node

        return resolve(data)

    @staticmethod
    def image_choice_letter(idx):
        """0 -> A, 1 -> B, ..., 25 -> Z, 26 -> AA (mirrors AnswerImage.GetLetter in Unity)."""
        if idx is None or idx < 0:
            return ""
        letter = ""
        idx += 1
        while idx > 0:
            idx, rem = divmod(idx - 1, 26)
            letter = chr(ord("A") + rem) + letter
        return letter

    @staticmethod
    def image_choice_label(idx, ans_obj):
        """Returns 'B' or 'B – caption' (mirrors AnswerImage.GetLabel in Unity)."""
        letter = ProjectService.image_choice_letter(idx)
        caption = ((ans_obj or {}).get("Text") or (ans_obj or {}).get("text") or "").strip()
        return f"{letter} – {caption}" if caption else letter

    @staticmethod
    def export_survey_responses_csv(project_name, user_id=None, repo=None):
        """Generates a CSV file formatted for Excel containing all submitted survey responses."""
        try:
            r = repo or ProjectService.repo
            if not r:
                return 500, "Repository not initialized"

            if user_id and not ProjectService.is_project_owner(project_name, user_id, repo=r):
                return 403, "Forbidden"

            # 1. Fetch survey definition
            status, survey_data = ProjectService.download_survey_data(project_name, repo=r)
            if status != 200 or not survey_data:
                survey_data = {}

            # Dereference Unity [SerializeReference] JSON structures
            survey_data = ProjectService.dereference_unity_json(survey_data)

            questions = survey_data.get("Questions") or survey_data.get("questions") or []

            # 2. Fetch responses
            query = {"project_name": project_name}
            collection = r.read_all_records(ProjectService.SURVEY_RESPONSES_COLLECTION)
            submissions = list(collection.find(query))

            if not submissions:
                return 404, "No responses found for this project"

            # 3. Build CSV headers and questions layout
            headers = ["Čas odeslání", "Název průzkumu"]
            column_descriptors = []

            for q_idx, q in enumerate(questions):
                q_id = q.get("Id") if q.get("Id") is not None else q.get("id")
                if q_id is None:
                    q_id = q_idx

                raw_title = q.get("Title") or q.get("title")
                q_title = raw_title.strip() if (raw_title and isinstance(raw_title, str) and raw_title.strip()) else f"Otázka {q_idx + 1}"
                q_type = q.get("QuestionType") if q.get("QuestionType") is not None else q.get("questionType")

                # Numeric or string enum handling
                # QuestionType: 5=MultipleChoiceGrid, 6=CheckboxGrid, 8=LinearScale
                is_grid = q_type in [5, 6, "MultipleChoiceGrid", "CheckboxGrid"]
                is_scale = q_type in [8, "LinearScale"]

                if is_grid:
                    rows = q.get("Rows") or q.get("rows") or []
                    for r_idx, row_name in enumerate(rows):
                        headers.append(f"{q_title} [{row_name}]")
                        column_descriptors.append({
                            "q_id": q_id,
                            "type": "grid",
                            "q_obj": q,
                            "row_idx": r_idx
                        })
                elif is_scale:
                    answers = q.get("Answers") or q.get("answers") or []
                    if len(answers) > 1:
                        for r_idx, ans in enumerate(answers):
                            ans_txt = ans.get("Text") or ans.get("text") or f"Položka {r_idx+1}"
                            headers.append(f"{q_title} [{ans_txt}]")
                            column_descriptors.append({
                                "q_id": q_id,
                                "type": "scale",
                                "q_obj": q,
                                "row_idx": r_idx
                            })
                    else:
                        headers.append(q_title)
                        column_descriptors.append({
                            "q_id": q_id,
                            "type": "scale",
                            "q_obj": q,
                            "row_idx": 0
                        })
                else:
                    headers.append(q_title)
                    column_descriptors.append({
                        "q_id": q_id,
                        "type": "standard",
                        "q_obj": q
                    })

            # If survey had no questions defined, build headers dynamically from response data
            if not column_descriptors:
                headers = ["Čas odeslání", "Název průzkumu", "Data odpovědí"]

            output = io.StringIO()
            writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_MINIMAL)
            writer.writerow(headers)

            # 4. Write data rows
            for sub in submissions:
                submitted_at = sub.get("submitted_at", "")
                data = sub.get("response_data", {})
                data = ProjectService.dereference_unity_json(data)

                survey_name = data.get("SurveyName") or data.get("surveyName") or project_name
                timestamp = data.get("Timestamp") or data.get("timestamp") or submitted_at

                if not column_descriptors:
                    writer.writerow([timestamp, survey_name, json.dumps(data, ensure_ascii=False)])
                    continue

                responses = data.get("Responses") or data.get("responses") or []

                row_values = [timestamp, survey_name]

                for desc in column_descriptors:
                    q_id = desc["q_id"]
                    q_obj = desc["q_obj"]
                    col_type = desc["type"]

                    resp = next((r for r in responses if (r.get("QuestionId") == q_id or r.get("questionId") == q_id or r.get("Id") == q_id)), None)
                    if not resp:
                        row_values.append("")
                        continue

                    if col_type == "grid":
                        row_idx = desc["row_idx"]
                        grid_resps = resp.get("GridResponses") or resp.get("gridResponses") or []
                        row_resp = next((gr for gr in grid_resps if (gr.get("RowIdx") == row_idx or gr.get("rowIdx") == row_idx)), None)

                        if not row_resp:
                            row_values.append("")
                        else:
                            cols = q_obj.get("Columns") or q_obj.get("columns") or []
                            sel_col = row_resp.get("SelectedColumnIdx") if row_resp.get("SelectedColumnIdx") is not None else row_resp.get("selectedColumnIdx", -1)
                            sel_cols = row_resp.get("SelectedColumnIndices") or row_resp.get("selectedColumnIndices") or []

                            if sel_cols:
                                txts = [cols[c] if 0 <= c < len(cols) else str(c+1) for c in sel_cols]
                                row_values.append(", ".join(txts))
                            elif sel_col is not None and sel_col >= 0:
                                txt = cols[sel_col] if 0 <= sel_col < len(cols) else str(sel_col+1)
                                row_values.append(txt)
                            else:
                                row_values.append("")

                    elif col_type == "scale":
                        row_idx = desc["row_idx"]
                        scale_resps = resp.get("ScaleResponses") or resp.get("scaleResponses") or []
                        scale_resp = next((sr for sr in scale_resps if (sr.get("RowIdx") == row_idx or sr.get("rowIdx") == row_idx)), None)

                        if scale_resp:
                            val = scale_resp.get("Value") if scale_resp.get("Value") is not None else scale_resp.get("value", "")
                            row_values.append(str(val))
                        else:
                            sel_idx = resp.get("SelectedIdx") if resp.get("SelectedIdx") is not None else resp.get("selectedIdx", -1)
                            row_values.append(str(sel_idx) if sel_idx is not None and sel_idx >= 0 else "")

                    else: # Standard question (Choice, Text, Dropdown, Image)
                        resp_text = resp.get("ResponseText") or resp.get("responseText") or ""
                        sel_idx = resp.get("SelectedIdx") if resp.get("SelectedIdx") is not None else resp.get("selectedIdx", -1)
                        sel_indices = resp.get("SelectedIndices") or resp.get("selectedIndices") or []
                        answers = q_obj.get("Answers") or q_obj.get("answers") or []
                        q_type = q_obj.get("QuestionType") if q_obj.get("QuestionType") is not None else q_obj.get("questionType")

                        # Text questions (ShortAnswer=2, Paragraph=3)
                        if q_type in [2, 3, "ShortAnswer", "Paragraph"] or (not answers and resp_text):
                            row_values.append(resp_text)
                        # Image choice (7): letter + optional caption, never the image file name
                        elif q_type in [7, "ImageChoice"]:
                            label = resp.get("SelectedLabel") or resp.get("selectedLabel") or ""
                            if not label and sel_idx is not None and sel_idx >= 0:
                                # Older responses without SelectedLabel: derive it from the survey
                                ans_obj = answers[sel_idx] if 0 <= sel_idx < len(answers) else {}
                                label = ProjectService.image_choice_label(sel_idx, ans_obj)
                            row_values.append(label)
                        elif sel_indices:
                            ans_texts = []
                            for idx in sel_indices:
                                if 0 <= idx < len(answers):
                                    ans_obj = answers[idx]
                                    txt = ans_obj.get("Text") or ans_obj.get("text") or ans_obj.get("ImageID") or f"Možnost {idx+1}"
                                    ans_texts.append(txt)
                                else:
                                    ans_texts.append(str(idx+1))
                            if resp_text:
                                ans_texts.append(resp_text)
                            row_values.append("; ".join(ans_texts))
                        elif sel_idx is not None and sel_idx >= 0:
                            ans_text = ""
                            if 0 <= sel_idx < len(answers):
                                ans_obj = answers[sel_idx]
                                ans_text = ans_obj.get("Text") or ans_obj.get("text") or ans_obj.get("ImageID") or f"Možnost {sel_idx+1}"
                            if resp_text:
                                ans_text = f"{ans_text} ({resp_text})" if ans_text else resp_text
                            row_values.append(ans_text if ans_text else (resp_text if resp_text else ""))
                        elif resp_text:
                            row_values.append(resp_text)
                        else:
                            row_values.append("")

                writer.writerow(row_values)

            # Prepend UTF-8 BOM so Excel opens Czech characters properly
            csv_content = '\ufeff' + output.getvalue()
            return 200, csv_content

        except Exception as e:
            LoggerService.exception(f"Error exporting survey responses CSV: {e}")
            return 500, str(e)

    @staticmethod
    def download_data(name):
        try:
            project = ProjectService.load_project(name)
            file_path = project.get_save_data_path()
            if os.path.exists(file_path):
                with open(file_path, 'r', encoding='utf-8') as file:
                    return 200, file.read()
            else:
                return 404, None
        except FileNotFoundError:  # no such project
            return 404, None
        except Exception as e:
            LoggerService.exception(f"Download data of {name!r} failed: {e}")
            return 500, None

    @staticmethod
    def download_models(project_name, asset_hash, file_name):
        try:
            if not ProjectService.is_valid_asset_id(asset_hash) or not is_safe_path_component(file_name):
                return 404, None

            project = ProjectService.load_project(project_name)

            asset_dir = os.path.join(project.models_dir, asset_hash)
            file_path = os.path.join(asset_dir, file_name)

            if os.path.exists(file_path):
                return 200, (asset_dir, file_name)
            else:
                return 404, None

        except FileNotFoundError:  # no such project
            return 404, None
        except Exception as e:
            return 500, None


    @staticmethod
    def create_project_with_data(name, project_id, description="", image_id="", owner=""):
        try:
            # Creating over an existing project would make the caller its owner and wipe its save data
            if ProjectService.project_exists(name):
                LoggerService.warning(f"Create project refused, the name is taken: {name}")
                return 409, "A project with this name already exists"

            project = Project(name, create=True)
            file_path = project.get_save_data_path()

            data = {
                "projectName": name,
                "projectId": project_id,
                "projectDescription": description,
                "projectImageID": image_id,
                "owner": owner,
                "hasSurvey": False,
                "respondentCount": 0
            }
            with open(file_path, "w", encoding='utf-8') as file:
                file.write(json.dumps(data))

            if ProjectService.repo:
                try:
                    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    project_doc = {
                        "name": name,
                        "projectName": name,
                        "projectId": project_id,
                        "projectDescription": description,
                        "projectImageID": image_id,
                        "owner": owner,
                        "hasSurvey": False,
                        "respondentCount": 0,
                        "visitCount": 0,
                        "uniqueVisitorCount": 0,
                        "created_at": now,
                        "updated_at": now
                    }
                    query = {"projectName": name}
                    existing = ProjectService.repo.read_record(ProjectService.PROJECT_COLLECTION, query)
                    if not existing:
                        existing = ProjectService.repo.read_record(ProjectService.PROJECT_COLLECTION, {"name": name})

                    if existing:
                        if not owner and "owner" in existing:
                            project_doc["owner"] = existing["owner"]
                        if "hasSurvey" in existing:
                            project_doc["hasSurvey"] = existing["hasSurvey"]
                        for counter in ("respondentCount", "visitCount", "uniqueVisitorCount"):
                            if counter in existing:
                                project_doc[counter] = existing[counter]
                        ProjectService.repo.update_record(ProjectService.PROJECT_COLLECTION, {"_id": existing["_id"]}, project_doc)
                    else:
                        ProjectService.repo.create_record(ProjectService.PROJECT_COLLECTION, project_doc)
                except Exception as mongo_err:
                    LoggerService.exception(f"Error saving project to Mongo: {mongo_err}")

            return 201, None
        except Exception as e:
            LoggerService.exception(f"Failed to create project {name} with data: {e}")
            return 500, None


    @staticmethod
    def delete_project(name, user_id=None):
        """Delete the project directory and its contents."""
        try:
            if user_id and not ProjectService.is_project_owner(name, user_id):
                return 403, "Forbidden"

            project_path = ProjectService.project_path(name)
            if os.path.exists(project_path):
                shutil.rmtree(project_path)

                if ProjectService.repo:
                    try:
                        ProjectService.repo.delete_record(ProjectService.PROJECT_COLLECTION, {"projectName": name})
                        ProjectService.repo.delete_record(ProjectService.PROJECT_COLLECTION, {"name": name})
                    except Exception as mongo_err:
                        LoggerService.exception(f"Error deleting project from Mongo: {mongo_err}")

                return 200, None
            else:
                return 404, None
        except Exception as e:
            LoggerService.exception(f"Failed to delete project {name}: {e}")
            return 500, None

    @staticmethod
    def edit_project_name(old_name, new_name, user_id=None):
        try:
            if user_id and not ProjectService.is_project_owner(old_name, user_id):
                return 403, "Forbidden"

            old_path = ProjectService.project_path(old_name)
            new_path = ProjectService.project_path(new_name)

            if not os.path.exists(old_path):
                return 404, None

            # Renaming onto another project would merge into its folder and leave two records with its name
            if new_name != old_name and ProjectService.project_exists(new_name):
                return 409, "A project with this name already exists"

            os.rename(old_path, new_path)

            save_path = os.path.join(new_path, "saveData.txt")
            if os.path.exists(save_path):
                with open(save_path, "r+", encoding='utf-8') as f:
                    data = json.load(f)
                    data["projectName"] = new_name
                    f.seek(0)
                    f.truncate()
                    json.dump(data, f, indent=4)

            if ProjectService.repo:
                try:
                    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    ProjectService.repo.update_record(
                        ProjectService.PROJECT_COLLECTION,
                        {"projectName": old_name},
                        {"projectName": new_name, "name": new_name, "updated_at": now}
                    )
                    ProjectService.repo.update_record(
                        ProjectService.PROJECT_COLLECTION,
                        {"name": old_name},
                        {"projectName": new_name, "name": new_name, "updated_at": now}
                    )
                except Exception as mongo_err:
                    LoggerService.exception(f"Error updating project name in Mongo: {mongo_err}")

            return 200, None
        except Exception as e:
            LoggerService.exception(f"Failed to edit project name {old_name} to {new_name}: {e}")
            return 500, None

    @staticmethod
    def edit_project_metadata(old_name, new_name, description, image_id, user_id=None):
        try:
            if user_id and not ProjectService.is_project_owner(old_name, user_id):
                return 403, "Forbidden"

            # Helper function to strip forbidden Windows characters for folder paths
            def sanitize_folder_name(name):
                return re.sub(r'[\\/*?:"<>|]', "", name).strip()

            sanitized_old = sanitize_folder_name(old_name)
            sanitized_new = sanitize_folder_name(new_name)

            old_path = ProjectService.project_path(sanitized_old)
            new_path = ProjectService.project_path(sanitized_new)

            if not os.path.exists(old_path):
                LoggerService.warning(f"Edit project: folder does not exist {old_path}")
                return 404, None

            # 1. Handle physical directory rename using sanitized names
            if sanitized_old != sanitized_new:
                if os.path.exists(new_path):
                    return 409, "A project directory with the new name already exists"
                os.rename(old_path, new_path)
                current_project_path = new_path
            else:
                current_project_path = old_path

            # 2. Update the contents of saveData.txt (Allows the raw name with '?')
            save_path = os.path.join(current_project_path, "saveData.txt")

            data = {}
            if os.path.exists(save_path):
                with open(save_path, "r", encoding='utf-8') as f:
                    content = f.read().strip()
                    if content:
                        try:
                            data = json.loads(content)
                        except json.JSONDecodeError:
                            data = {}

            # The JSON preserves the beautiful display name, even if it has '?'
            data["projectName"] = new_name
            data["projectDescription"] = description if description is not None else ""
            data["projectImageID"] = image_id if image_id is not None else ""

            # Overwrite cleanly using 'w'
            with open(save_path, "w", encoding='utf-8') as f:
                json.dump(data, f, indent=4)

            if ProjectService.repo:
                try:
                    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    update_data = {
                        "name": new_name,
                        "projectName": new_name,
                        "projectDescription": description if description is not None else "",
                        "projectImageID": image_id if image_id is not None else "",
                        "updated_at": now
                    }
                    if "owner" in data:
                        update_data["owner"] = data["owner"]
                    ProjectService.repo.update_record(
                        ProjectService.PROJECT_COLLECTION,
                        {"projectName": old_name},
                        update_data
                    )
                    ProjectService.repo.update_record(
                        ProjectService.PROJECT_COLLECTION,
                        {"name": old_name},
                        update_data
                    )
                except Exception as mongo_err:
                    LoggerService.exception(f"Error editing project metadata in Mongo: {mongo_err}")

            return 200, None
        except Exception as e:
            LoggerService.exception(f"Error editing project metadata: {e}")
            return 500, None

    @staticmethod
    def get_project_editor_data(name):
        """Return the save data for a given project."""
        project = Project(name)
        save_data_path = project.get_save_data_path()
        if os.path.exists(save_data_path):
            with open(save_data_path, 'r', encoding='utf-8') as file:
                return file.read()
        else:
            raise FileNotFoundError(f"Save data for project {name} not found")

    @staticmethod
    def duplicate_project(old_name, new_name, user_id=None):
        if user_id and not ProjectService.is_project_owner(old_name, user_id):
            return 403, "Forbidden"

        root = ProjectService.projects_root
        old_path = ProjectService.project_path(old_name)

        if not os.path.exists(old_path):
            return 404, None

        # Find next free "(n)" name
        index = 1
        while True:
            new_name = f"{old_name} ({index})"
            new_path = os.path.join(root, new_name)
            if not os.path.exists(new_path):
                break
            index += 1

        shutil.copytree(old_path, new_path)

        save_path = os.path.join(new_path, "saveData.txt")
        new_project_id = str(uuid.uuid4())
        desc = ""
        img_id = ""
        owner = str(user_id) if user_id else ""
        has_survey_copied = False
        if os.path.exists(save_path):
            with open(save_path, "r+", encoding='utf-8') as f:
                data = json.load(f)
                data["projectName"] = new_name
                data["projectId"] = new_project_id
                desc = data.get("projectDescription", "")
                img_id = data.get("projectImageID", "")
                if not owner:
                    owner = data.get("owner", "")
                data["owner"] = owner
                has_survey_copied = bool(data.get("hasSurvey", False))
                data["hasSurvey"] = has_survey_copied
                data["respondentCount"] = 0
                f.seek(0)
                f.truncate()
                json.dump(data, f, indent=4)

        if ProjectService.repo:
            try:
                orig_doc = ProjectService.repo.read_record(ProjectService.PROJECT_COLLECTION, {"projectName": old_name})
                if not orig_doc:
                    orig_doc = ProjectService.repo.read_record(ProjectService.PROJECT_COLLECTION, {"name": old_name})
                if orig_doc and "hasSurvey" in orig_doc:
                    has_survey_copied = bool(orig_doc.get("hasSurvey", False))

                now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                new_doc = {
                    "name": new_name,
                    "projectName": new_name,
                    "projectId": new_project_id,
                    "projectDescription": desc,
                    "projectImageID": img_id,
                    "owner": owner,
                    "hasSurvey": has_survey_copied,
                    "respondentCount": 0,
                    "visitCount": 0,
                    "uniqueVisitorCount": 0,
                    "created_at": now,
                    "updated_at": now
                }
                ProjectService.repo.create_record(ProjectService.PROJECT_COLLECTION, new_doc)
            except Exception as mongo_err:
                LoggerService.exception(f"Error saving duplicated project to Mongo: {mongo_err}")

        return 201, None




    @staticmethod
    def get_all_projects(owner_id=None):
        try:
            if not owner_id:
                return 200, []

            owner_str = str(owner_id)

            if ProjectService.repo:
                try:
                    collection = ProjectService.repo.read_all_records(ProjectService.PROJECT_COLLECTION)
                    records = collection.find({"owner": owner_str})
                    projects = []
                    for doc in records:
                        projects.append({
                            "projectName": doc.get("projectName") or doc.get("name", ""),
                            "projectId": doc.get("projectId", ""),
                            "projectDescription": doc.get("projectDescription", ""),
                            "projectImageID": doc.get("projectImageID", ""),
                            "owner": doc.get("owner", ""),
                            "hasSurvey": bool(doc.get("hasSurvey", False)),
                            "respondentCount": int(doc.get("respondentCount", 0)),
                            "visitCount": int(doc.get("visitCount", 0)),
                            "uniqueVisitorCount": int(doc.get("uniqueVisitorCount", 0))
                        })
                    return 200, projects
                except Exception as mongo_err:
                    LoggerService.exception(f"Error fetching projects from Mongo: {mongo_err}")

            root = ProjectService.projects_root
            projects = []

            for name in os.listdir(root):
                project_path = os.path.join(root, name)
                if not os.path.isdir(project_path):
                    continue

                save_path = os.path.join(project_path, "saveData.txt")
                if os.path.exists(save_path):
                    with open(save_path, "r", encoding='utf-8') as f:
                        try:
                            data = json.load(f)
                            if str(data.get("owner", "")) == owner_str:
                                projects.append({
                                    "projectName": data.get("projectName"),
                                    "projectId": data.get("projectId"),
                                    "projectDescription": data.get("projectDescription", ""),
                                    "projectImageID": data.get("projectImageID", ""),
                                    "owner": data.get("owner", ""),
                                    "hasSurvey": bool(data.get("hasSurvey", False)),
                                    "respondentCount": int(data.get("respondentCount", 0)),
                                    "visitCount": int(data.get("visitCount", 0)),
                                    "uniqueVisitorCount": int(data.get("uniqueVisitorCount", 0))
                                })
                        except:
                            continue

            return 200, projects  # Return list directly

        except Exception as e:
            LoggerService.exception(f"Error in get_all_projects: {e}")
            return 500, None


    @staticmethod
    def load_project(name):
        project_path = ProjectService.project_path(name)
        if not os.path.exists(project_path):
            raise FileNotFoundError
        return Project(name, create=False)


    @staticmethod
    def create_new_project(name):
        return Project(name, create=True)




class Project:
    def __init__(self, name, create=True):
        self.name = name
        self.project_dir = ProjectService.project_path(name)
        self.models_dir = os.path.join(self.project_dir, 'models')
        self.images_dir = os.path.join(self.project_dir, 'images')
        if create:
            self.setup_project_directories()


    def setup_project_directories(self):
        """Create the project directory and models directory if they don't exist."""
        if not os.path.exists(self.project_dir):
            LoggerService.info(f"Created project folder {self.project_dir}")
            os.makedirs(self.project_dir)
        if not os.path.exists(self.models_dir):
            LoggerService.info(f"Created models folder {self.models_dir}")
            os.makedirs(self.models_dir)
        if not os.path.exists(self.images_dir):
            os.makedirs(self.images_dir)

        save_path = self.get_save_data_path()
        if not os.path.exists(self.get_save_data_path()):
            with open(save_path, 'w', encoding='utf-8') as f:
                f.write("")

    def get_save_data_path(self):
        """Return the path for the saveData.txt file."""
        return os.path.join(self.project_dir, 'saveData.txt')

    def get_model_path(self, asset_hash, file_name):
        """
        Return full path to a specific file inside an asset folder.
        """
        return os.path.join(self.get_asset_folder_path(asset_hash), file_name)

    def get_asset_folder_path(self, asset_hash):
        """
        Return the folder path for a given asset inside the models directory.
        """
        return os.path.join(self.models_dir, asset_hash)

    def get_survey_data_path(self):
        """Return the path for the survey.txt file."""
        return os.path.join(self.project_dir, 'survey.json')


class InvalidNameError(ValueError):
    """A project name, asset ID or file name that isn't a plain folder or file name."""


def is_safe_path_component(name, max_bytes=255):
    """
    True for a plain folder or file name: not empty, not '.' or '..', no path separators or control characters,
    and short enough for the file system. Letters with diacritics, spaces and brackets are fine.
    """
    if not isinstance(name, str) or not name.strip() or name.strip() in ('.', '..'):
        return False
    if '/' in name or '\\' in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return False
    return len(name.encode('utf-8')) <= max_bytes


def is_path_inside(path, folder):
    """True when path is inside folder (links resolved), the last check before writing a file."""
    try:
        path = os.path.realpath(path)
        folder = os.path.realpath(folder)
        return path != folder and os.path.commonpath([path, folder]) == folder
    except ValueError:  # different drives on Windows
        return False


def sanitize_upload_filename(raw_filename):
    """
    Decodes RFC 2047 MIME encoding used by Unity for non-ASCII filenames, and keeps only the file name: a client
    can send any path ('../../App.py', 'C:\\x\\y.obj'). Returns "" when no usable file name is left.
    """
    if not raw_filename:
        return ""
    try:
        decoded_parts = decode_header(raw_filename)
        filename_parts = []
        for text, encoding in decoded_parts:
            if isinstance(text, bytes):
                filename_parts.append(text.decode(encoding or 'utf-8', errors='ignore'))
            else:
                filename_parts.append(text)
        name = "".join(filename_parts)
    except Exception:
        name = raw_filename  # Fallback to original if decoding fails

    name = name.replace('\\', '/').rsplit('/', 1)[-1].strip()
    return name if is_safe_path_component(name) else ""
