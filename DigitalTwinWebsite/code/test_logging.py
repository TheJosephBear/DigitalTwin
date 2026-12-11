import os
import unittest
from dataclasses import replace

from bson import ObjectId

os.chdir(os.path.dirname(os.path.abspath(__file__)))

import App
from App import app
from services.logger_service import DailyFileHandler, LoggerService, LogSettings, mask_ip


class NoUsers:
    """Stands in for MongoRepository: a database without users, so every login fails."""
    def read_record(self, collection_name, query):
        return None


class LoggingTestCase(unittest.TestCase):
    """The LOG_* settings decide what the request lines and security events keep about the visitor."""

    def setUp(self):
        app.config['TESTING'] = True
        app.config['SECRET_KEY'] = 'test_secret_key'
        self.orig_settings = LoggerService.settings
        self.orig_repo = App.account_service._repository
        App.account_service._repository = NoUsers()
        self.client = app.test_client()

    def tearDown(self):
        LoggerService.settings = self.orig_settings
        App.account_service._repository = self.orig_repo

    def use(self, **changes):
        LoggerService.settings = replace(LogSettings(), **changes)

    def logged(self, method, path, **kwargs):
        """The log lines of one request."""
        with self.assertLogs(app.logger, level="INFO") as logs:
            getattr(self.client, method)(path, environ_base={"REMOTE_ADDR": "203.0.113.57"},
                                         headers={"User-Agent": "TestBrowser/1.0"}, **kwargs)
        return [record.getMessage() for record in logs.records]

    def failed_login_lines(self):
        return self.logged("post", "/login?from=test", data={"username": "anna", "password": "wrong"})

    def test_defaults_keep_everything(self):
        self.use()
        lines = self.failed_login_lines()
        request_line = next(line for line in lines if " POST " in line)
        self.assertIn("/login?from=test", request_line)
        self.assertIn("ip=203.0.113.57", request_line)
        self.assertIn("status=401", request_line)
        self.assertIn("ua=TestBrowser/1.0", request_line)
        event = next(line for line in lines if "event=login" in line)
        self.assertIn("result=wrong_credentials", event)
        self.assertIn("username=anna", event)
        self.assertIn("ip=203.0.113.57", event)
        # The login logs its own event: no access_denied on top
        self.assertFalse(any("access_denied" in line for line in lines))
        self.assertFalse(any("wrong" in line and "password" in line for line in lines))

    def test_masked_ip(self):
        self.use(client_ip="masked")
        text = "\n".join(self.failed_login_lines())
        self.assertNotIn("203.0.113.57", text)
        self.assertIn("ip=203.0.113.0", text)

    def test_everything_off(self):
        self.use(client_ip="off", query_string=False, user_agent=False, usernames=False)
        lines = self.failed_login_lines()
        text = "\n".join(lines)
        for kept in ("203.0.113", "ip=", "from=test", "TestBrowser", "anna"):
            self.assertNotIn(kept, text)
        self.assertTrue(any("event=login" in line for line in lines))

    def test_requests_and_security_events_off(self):
        self.use(requests=False, security_events=False)
        with self.assertNoLogs(app.logger, level="INFO"):
            self.client.post("/login", data={"username": "anna", "password": "wrong"})

    def test_user_id(self):
        user_id = str(ObjectId())
        with self.client.session_transaction() as sess:
            sess['logged_in_id'] = user_id
        self.use()
        self.assertTrue(any(f"user={user_id}" in line for line in self.logged("post", "/logout")))
        with self.client.session_transaction() as sess:
            sess['logged_in_id'] = user_id
        self.use(user_id=False)
        self.assertFalse(any(user_id in line for line in self.logged("post", "/logout")))

    def test_login_without_a_name(self):
        self.use()
        lines = self.logged("post", "/login", data={"username": "", "password": ""})
        self.assertTrue(any("event=login" in line and "result=no_credentials" in line for line in lines))

    def session_cookie(self, secret_key):
        from flask import Flask
        other = Flask("other_server")
        other.secret_key = secret_key
        return other.session_interface.get_signing_serializer(other).dumps({"logged_in_id": str(ObjectId())})

    def test_cookie_of_another_server(self):
        # A client logged in to a test server with another SECRET_KEY tries its stored session here
        self.use()
        self.client.set_cookie("session", self.session_cookie("another_servers_key"))
        with self.assertLogs(app.logger, level="INFO") as logs:
            res = self.client.post("/login", data={"username": "", "password": ""})
        lines = [record.getMessage() for record in logs.records]
        self.assertTrue(any("event=invalid_session_cookie" in line and "reason=bad_signature" in line
                            for line in lines))
        self.assertTrue(any("result=no_credentials" in line for line in lines))
        # The response deletes the cookie, so the client stops sending it
        deleted = [header for header in res.headers.getlist("Set-Cookie") if header.startswith("session=;")]
        self.assertEqual(len(deleted), 1)

    def test_valid_cookie_is_not_reported(self):
        self.use()
        self.client.set_cookie("session", self.session_cookie(app.config["SECRET_KEY"]))
        lines = self.logged("get", "/getAllProjects")
        self.assertFalse(any("invalid_session_cookie" in line for line in lines))

    def test_refused_request_is_a_security_event(self):
        self.use()
        lines = self.logged("get", "/getAllProjects")
        self.assertTrue(any("event=access_denied" in line and "status=401" in line for line in lines))

    def test_lines_carry_the_request_id_from_nginx(self):
        self.use()
        with self.assertLogs(app.logger, level="INFO") as logs:
            self.client.post("/login", data={"username": "anna", "password": "wrong"},
                             headers={"X-Request-ID": "0123456789abcdef0123456789abcdef"})
        self.assertTrue(all(record.getMessage().startswith("[0123456789abcdef0123456789abcdef] ")
                            for record in logs.records))

    def test_visitor_values_cannot_forge_a_line(self):
        self.use()
        lines = self.logged("post", "/login", data={"username": "x\nsecurity event=login result=ok", "password": "p"})
        self.assertFalse(any(line.startswith("security event=login result=ok") for line in lines))
        self.assertTrue(all("\n" not in line for line in lines))

    def test_healthcheck_is_not_logged(self):
        self.use()
        with self.assertNoLogs(app.logger, level="INFO"):
            self.client.get("/healthz")

    def test_settings_from_env(self):
        names = ("LOG_CLIENT_IP", "LOG_DEBUG_DATA", "LOG_USERNAMES")
        saved = {name: os.environ.get(name) for name in names}
        try:
            os.environ.update(LOG_CLIENT_IP="masked", LOG_DEBUG_DATA="0", LOG_USERNAMES="")
            settings = LogSettings.from_env()
            self.assertEqual(settings.client_ip, "masked")
            self.assertFalse(settings.debug_data)
            self.assertTrue(settings.usernames)  # empty means the default
            os.environ["LOG_CLIENT_IP"] = "everything"
            self.assertEqual(LogSettings.from_env().client_ip, "full")
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_day_files(self):
        import logging
        import tempfile
        import time
        with tempfile.TemporaryDirectory() as directory:
            handler = DailyFileHandler(directory, "app")
            handler.setFormatter(logging.Formatter("%(message)s"))
            for created, message in ((86400 * 20000 + 10, "first day"), (86400 * 20001 + 10, "second day"),
                                     (86400 * 20001 + 20, "line\nwith a break")):
                record = logging.LogRecord("t", logging.INFO, __file__, 1, message, None, None)
                record.created = created
                handler.emit(record)
            handler.close()
            first = time.strftime("%Y-%m-%d", time.gmtime(86400 * 20000))
            second = time.strftime("%Y-%m-%d", time.gmtime(86400 * 20001))
            self.assertEqual(sorted(os.listdir(directory)), [f"app-{first}.log", f"app-{second}.log"])
            with open(os.path.join(directory, f"app-{second}.log"), "rb") as file:
                self.assertEqual(file.read(), b"second day\nline\nwith a break\n")

    def test_day_file_folder_missing(self):
        import logging
        handler = DailyFileHandler(os.path.join(os.getcwd(), "no-such-folder-for-logs"), "app")
        record = logging.LogRecord("t", logging.INFO, __file__, 1, "lost", None, None)
        # Reported on stderr, not raised into the request
        handler.emit(record)
        handler.close()

    def test_mask_ip(self):
        self.assertEqual(mask_ip("203.0.113.57"), "203.0.113.0")
        self.assertEqual(mask_ip("2001:db8:1234:5678::1"), "2001:db8:1234::")
        self.assertEqual(mask_ip("not an address"), "-")


if __name__ == "__main__":
    unittest.main()
