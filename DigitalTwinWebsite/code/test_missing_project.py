"""
Downloads from a project that doesn't exist answer 404 (they answered 500), and /download without a project name 400.

Run from this folder: python -m unittest test_missing_project
"""
import os
import shutil
import unittest

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from App import app, ProjectService

MISSING = "AutomatedTest_no_such_project"
EXISTING = "AutomatedTest_MissingProject_existing"


class MissingProjectTestCase(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        shutil.rmtree(ProjectService.project_path(MISSING), ignore_errors=True)

    def test_downloads_of_a_missing_project_are_404(self):
        for url in [
            f"/download?project_name={MISSING}",
            f"/download_preview_image?project_name={MISSING}",
            f"/download_image_files?project_name={MISSING}&asset_hash=img1",
            f"/downloadModels?project_name={MISSING}&asset_hash=abc&file_name=a.obj",
            f"/list_model_files?project_name={MISSING}&asset_hash=abc",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
        # Asking doesn't create the project folder
        self.assertFalse(os.path.exists(ProjectService.project_path(MISSING)))

    def test_download_without_project_name_is_400(self):
        self.assertEqual(self.client.get("/download").status_code, 400)
        self.assertEqual(self.client.get("/download?project_name=%20").status_code, 400)

    def test_download_of_an_existing_project_still_works(self):
        path = ProjectService.project_path(EXISTING)
        os.makedirs(path, exist_ok=True)
        try:
            with open(os.path.join(path, "saveData.txt"), "w", encoding="utf-8") as f:
                f.write('{"projectName": "x"}')
            res = self.client.get(f"/download?project_name={EXISTING}")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_data(as_text=True), '{"projectName": "x"}')

            # A project folder without save data is 404 too
            os.remove(os.path.join(path, "saveData.txt"))
            self.assertEqual(self.client.get(f"/download?project_name={EXISTING}").status_code, 404)
        finally:
            shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
