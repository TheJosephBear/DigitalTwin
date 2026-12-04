"""
Project file downloads behind the nginx container (BEHIND_NGINX=1): Flask checks the request and answers with
X-Accel-Redirect, nginx sends the file. Without BEHIND_NGINX Flask sends the file itself.

Run from this folder: python -m unittest test_nginx_handoff
"""
import os
import shutil
import unittest
from urllib.parse import quote

os.chdir(os.path.dirname(os.path.abspath(__file__)))

import App
from App import app, ProjectService

PROJECT = "AutomatedTest_NginxHandoff ž"
ASSET = "e2eabc123"
MODEL = "Žlutý kůň.obj"
IMAGE_ID = "img_1"


class NginxHandoffTestCase(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        self.project_dir = ProjectService.project_path(PROJECT)
        os.makedirs(os.path.join(self.project_dir, "models", ASSET))
        os.makedirs(os.path.join(self.project_dir, "images", IMAGE_ID))
        os.makedirs(os.path.join(self.project_dir, "preview"))
        with open(os.path.join(self.project_dir, "models", ASSET, MODEL), "wb") as f:
            f.write(b"v 0 0 0\n")
        with open(os.path.join(self.project_dir, "images", IMAGE_ID, "a.png"), "wb") as f:
            f.write(b"png")
        with open(os.path.join(self.project_dir, "preview", "p.jpg"), "wb") as f:
            f.write(b"jpg")
        self.orig = App.BEHIND_NGINX

    def tearDown(self):
        App.BEHIND_NGINX = self.orig
        shutil.rmtree(self.project_dir, ignore_errors=True)

    def model(self):
        return self.client.get("/downloadModels", query_string={
            "project_name": PROJECT, "asset_hash": ASSET, "file_name": MODEL})

    def test_without_nginx_flask_sends_the_file(self):
        App.BEHIND_NGINX = False
        res = self.model()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, b"v 0 0 0\n")
        self.assertNotIn("X-Accel-Redirect", res.headers)

    def test_behind_nginx_model_is_handed_to_nginx(self):
        App.BEHIND_NGINX = True
        res = self.model()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, b"")
        self.assertEqual(res.headers["X-Accel-Redirect"],
                         "/_protected/projects/" + quote(f"{PROJECT}/models/{ASSET}/{MODEL}"))
        # Latin-1 only, or the WSGI server refuses the header
        res.headers["X-Accel-Redirect"].encode("latin-1")
        disposition = res.headers["Content-Disposition"]
        self.assertTrue(disposition.startswith("attachment"))
        self.assertIn("filename*=UTF-8''" + quote(MODEL), disposition)
        disposition.encode("latin-1")

    def test_behind_nginx_image_keeps_no_cache(self):
        App.BEHIND_NGINX = True
        res = self.client.get("/download_image_files", query_string={"project_name": PROJECT, "asset_hash": IMAGE_ID})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["X-Accel-Redirect"],
                         "/_protected/projects/" + quote(f"{PROJECT}/images/{IMAGE_ID}/a.png"))
        self.assertEqual(res.headers["Cache-Control"], "no-cache")

    def test_behind_nginx_preview(self):
        App.BEHIND_NGINX = True
        res = self.client.get("/download_preview_image", query_string={"project_name": PROJECT})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["X-Accel-Redirect"],
                         "/_protected/projects/" + quote(f"{PROJECT}/preview/p.jpg"))

    def test_missing_model_is_404_both_ways(self):
        for behind in (False, True):
            App.BEHIND_NGINX = behind
            res = self.client.get("/downloadModels", query_string={
                "project_name": PROJECT, "asset_hash": ASSET, "file_name": "missing.obj"})
            self.assertEqual(res.status_code, 404, f"BEHIND_NGINX={behind}")


if __name__ == "__main__":
    unittest.main()
