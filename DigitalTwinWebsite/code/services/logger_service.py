"""
Logger Service - Centralized logging configuration for Flask application.

What the log keeps about visitors is chosen in .env with the LOG_* variables (README, "Logs"). Each one defaults to
the most detailed setting; turn off what isn't needed before release and state the rest in the privacy policy.
"""
import ipaddress
import logging
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, fields as dataclass_fields

try:
    import fcntl
except ImportError:  # Windows: day files without the lock
    fcntl = None

CLIENT_IP_MODES = ("full", "masked", "off")

# The ID nginx gives each request ($request_id, 32 hex digits), passed in X-Request-ID. Anything else is replaced.
_REQUEST_ID = re.compile(r"[0-9A-Za-z-]{8,64}")

# Values written as they are; anything else (spaces, quotes, line breaks a visitor sent) is quoted with repr,
# so one log line can't pass for two
_PLAIN_VALUE = re.compile(r"[\w.:/@+=,?&%-]+")


def _env_flag(name, default=True):
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


def mask_ip(ip):
    """The address with its host part zeroed: the last byte of IPv4 (/24), all but the first 48 bits of IPv6."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return "-"
    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False).network_address)


def _format_value(value):
    text = str(value)
    return text if _PLAIN_VALUE.fullmatch(text) else repr(text)


def _format_fields(items):
    return " ".join(f"{key}={_format_value(value)}" for key, value in items)


class DailyFileHandler(logging.Handler):
    """
    Writes each record to <directory>/<prefix>-YYYY-MM-DD.log, the file of the record's day (UTC, like nginx's
    access-YYYY-MM-DD.log). The "logs" service of docker-compose.yml deletes old files (LOG_RETENTION_DAYS).
    Every gunicorn worker appends to the same file, each record in one write under a lock on the file, so records
    don't mix and no process has to rotate the file under the others (logging's TimedRotatingFileHandler would).
    The lock matters where appending isn't atomic, as in a folder Docker Desktop mounts from Windows.
    """

    def __init__(self, directory, prefix):
        super().__init__()
        self.directory = directory
        self.prefix = prefix
        self._day = None
        self._fd = None
        self._failed_day = None

    def _file_for(self, day):
        if day != self._day or self._fd is None:
            self._close_file()
            path = os.path.join(self.directory, f"{self.prefix}-{day}.log")
            try:
                flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)  # O_BINARY: Windows
                self._fd = os.open(path, flags, 0o644)
            except OSError as err:
                # Reported once a day, on stderr (docker-compose logs); tried again with the next record
                if self._failed_day != day:
                    self._failed_day = day
                    sys.stderr.write(f"Log file {path} can't be opened: {err}\n")
                return None
            self._day = day
        return self._fd

    def _close_file(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def emit(self, record):
        try:
            data = (self.format(record) + "\n").encode("utf-8", "backslashreplace")
            self.acquire()
            try:
                fd = self._file_for(time.strftime("%Y-%m-%d", time.gmtime(record.created)))
                if fd is not None:
                    if fcntl:
                        fcntl.flock(fd, fcntl.LOCK_EX)
                    try:
                        os.write(fd, data)
                    finally:
                        if fcntl:
                            fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                self.release()
        except Exception:
            self.handleError(record)

    def close(self):
        self.acquire()
        try:
            self._close_file()
        finally:
            self.release()
        super().close()


@dataclass
class LogSettings:
    """What the log keeps. The env variable of each field is LOG_ plus its name in capitals."""
    client_ip: str = "full"        # full | masked (last part zeroed) | off
    requests: bool = True          # one line per request Flask answers: method, path, status, time taken
    query_string: bool = True      # ...with the query string (?project_name=...)
    user_agent: bool = True        # ...with the browser's User-Agent
    user_id: bool = True           # the logged-in user's ID, in request lines and security events
    usernames: bool = True         # the login name typed at login and registration
    security_events: bool = True   # logins, registrations, logouts, refused access, changes to projects
    debug_data: bool = True        # extra detail for debugging: form values, file lists, project lists
    tracebacks: bool = True        # the full traceback of errors the services catch

    @classmethod
    def from_env(cls):
        values = {}
        for field in dataclass_fields(cls):
            if field.name == "client_ip":
                mode = os.getenv("LOG_CLIENT_IP", "").strip().lower()
                values["client_ip"] = mode if mode in CLIENT_IP_MODES else cls.client_ip
            else:
                values[field.name] = _env_flag("LOG_" + field.name.upper(), field.default)
        return cls(**values)

    def describe(self):
        return " ".join(
            f"{field.name}={self._describe_value(getattr(self, field.name))}" for field in dataclass_fields(self)
        )

    @staticmethod
    def _describe_value(value):
        if isinstance(value, bool):
            return "on" if value else "off"
        return value


class LoggerService:
    """
    Centralized logging service that configures loggers based on environment.
    Handles both Gunicorn (production) and development/Vercel environments.
    """

    _logger = None
    _app = None
    settings = LogSettings()
    # Flask endpoint -> security event, logged with the request's result (register_request_hooks)
    _security_endpoints = {}
    # Form and query values logged with a security event, when the request has them
    _PROJECT_KEYS = ("project_name", "oldProjectName", "newProjectName", "projectName", "asset_hash")
    # Requests not worth a log line: the Docker HEALTHCHECK calls /healthz every 30 s
    _QUIET_ENDPOINTS = {"healthz"}

    @staticmethod
    def _describe_log_level(level):
        """Convert a numeric log level to its name when possible."""
        for level_name, level_value in logging.getLevelNamesMapping().items():
            if level_value == level:
                return level_name

        return str(level)

    @staticmethod
    def _resolve_log_level():
        """Resolve the configured log level from the environment."""
        level_name = os.getenv("LOG_LEVEL", "INFO").strip().upper()

        if level_name.isdigit():
            return int(level_name)

        return getattr(logging, level_name, logging.INFO)

    @classmethod
    def configure_app_logger(cls, app):
        """
        Configure Flask app logger based on runtime environment.

        Args:
            app: Flask application instance

        Returns:
            Configured logger instance
        """
        cls._app = app
        cls.settings = LogSettings.from_env()

        log_level = cls._resolve_log_level()

        # Always configure stdout logging first
        logging.basicConfig(
            level=log_level,
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            handlers=[logging.StreamHandler(sys.stdout)]
        )

        if __name__ != '__main__' and not os.getenv('VERCEL'):
            # Production: Running under Gunicorn (Docker)
            gunicorn_logger = logging.getLogger('gunicorn.error')
            app.logger.handlers = list(gunicorn_logger.handlers)
        else:
            # Development or Vercel: Use stdout directly
            pass

        # LOG_DIR (set in docker-compose.yml): also keep the log in day files there, Flask's and gunicorn's
        # (worker restarts, output of print)
        log_dir = os.getenv("LOG_DIR", "").strip()
        if log_dir:
            file_handler = DailyFileHandler(log_dir, "app")
            file_handler.setFormatter(logging.Formatter(
                '%(asctime)s [%(process)d] %(levelname)s %(name)s: %(message)s'))
            app.logger.addHandler(file_handler)
            gunicorn_error = logging.getLogger('gunicorn.error')
            if not any(isinstance(handler, DailyFileHandler) for handler in gunicorn_error.handlers):
                gunicorn_error.addHandler(file_handler)

        app.logger.setLevel(log_level)

        cls._logger = app.logger
        cls.info(f"Log level set to {cls._describe_log_level(app.logger.level)}")
        return app.logger

    @classmethod
    def log_startup_info(cls):
        """
        Log application startup information including environment variables.
        """
        cls.info("Logger initialized.")
        cls.info(f"FLASK_ENV: {os.getenv('FLASK_ENV')}")
        cls.info(f"Python version: {sys.version}")
        cls.info(f"Log settings: {cls.settings.describe()}")
        client_ip = os.getenv("LOG_CLIENT_IP", "").strip().lower()
        if client_ip and client_ip not in CLIENT_IP_MODES:
            cls.warning(f"LOG_CLIENT_IP={client_ip!r} is not one of {', '.join(CLIENT_IP_MODES)}; using full")

    # region: Writing

    @staticmethod
    def _with_request_id(message):
        """Prefixes the request's ID (the one in nginx's access log), so the lines of one request can be found."""
        from flask import g, has_request_context
        if has_request_context():
            request_id = getattr(g, "request_id", None)
            if request_id:
                return f"[{request_id}] {message}"
        return message

    @classmethod
    def _log(cls, level, message, exc_info=False):
        if cls._logger:
            cls._logger.log(level, cls._with_request_id(message), exc_info=exc_info)

    @classmethod
    def info(cls, message):
        """Log info level message"""
        cls._log(logging.INFO, message)

    @classmethod
    def debug(cls, message):
        """Log debug level message"""
        cls._log(logging.DEBUG, message)

    @classmethod
    def warning(cls, message):
        """Log warning level message"""
        cls._log(logging.WARNING, message)

    @classmethod
    def error(cls, message):
        """Log error level message"""
        cls._log(logging.ERROR, message)

    @classmethod
    def critical(cls, message):
        """Log critical level message"""
        cls._log(logging.CRITICAL, message)

    @classmethod
    def exception(cls, message):
        """Logs an error from inside an except block, with its traceback unless LOG_TRACEBACKS is off."""
        cls._log(logging.ERROR, message, exc_info=cls.settings.tracebacks)

    @classmethod
    def debug_data(cls, message):
        """Logs extra detail for debugging (form values, file lists, project lists) when LOG_DEBUG_DATA is on."""
        if cls.settings.debug_data:
            cls._log(logging.INFO, message)

    # endregion

    # region: Visitor data

    @classmethod
    def format_ip(cls, ip):
        """The client address as LOG_CLIENT_IP says to log it, None when it is not logged."""
        mode = cls.settings.client_ip
        if not ip or mode == "off":
            return None
        if mode == "masked":
            return mask_ip(ip)
        return ip

    @classmethod
    def _client_fields(cls):
        """The address and user of the current request, as far as the settings allow."""
        from flask import has_request_context, request, session
        if not has_request_context():
            return {}
        items = {}
        ip = cls.format_ip(request.remote_addr)
        if ip:
            items["ip"] = ip
        if cls.settings.user_id:
            user_id = session.get("logged_in_id")
            if user_id:
                items["user"] = user_id
        return items

    @classmethod
    def security(cls, event, level=logging.INFO, **values):
        """
        Logs a security event (LOG_SECURITY_EVENTS) with the client's address and user and the given values.
        A `username` value is left out unless LOG_USERNAMES is on, a `user` value unless LOG_USER_ID is on.
        """
        if not cls.settings.security_events:
            return
        items = {"event": event, **cls._client_fields()}
        items.update((key, value) for key, value in values.items() if value is not None and value != "")
        if not cls.settings.usernames:
            items.pop("username", None)
        if not cls.settings.user_id:
            items.pop("user", None)
        cls._log(level, "security " + _format_fields(items.items()))

    # endregion

    # region: Request hooks

    @classmethod
    def register_request_hooks(cls, app, security_endpoints=None):
        """
        Gives each request an ID and logs one line per request (LOG_REQUESTS) and a security event for the
        endpoints in security_endpoints (endpoint -> event name) and for any other refused request (401, 403).
        An endpoint mapped to None logs its own events (login: the outcome and the name typed).
        Register before the other before_request hooks, so their log lines carry the request ID.
        """
        cls._security_endpoints = dict(security_endpoints or {})
        app.before_request(cls._start_request)
        app.after_request(cls._finish_request)

    @classmethod
    def _start_request(cls):
        from flask import g, request
        request_id = request.headers.get("X-Request-ID", "")
        g.request_id = request_id if _REQUEST_ID.fullmatch(request_id) else uuid.uuid4().hex[:16]
        g.request_started = time.perf_counter()

    @classmethod
    def _finish_request(cls, response):
        from flask import g, request
        if request.endpoint in cls._QUIET_ENDPOINTS:
            return response

        status = response.status_code
        settings = cls.settings

        if settings.requests:
            path = request.path
            if settings.query_string and request.query_string:
                path = request.full_path
            items = {**cls._client_fields(), "status": status}
            started = getattr(g, "request_started", None)
            if started is not None:
                items["ms"] = round((time.perf_counter() - started) * 1000)
            if settings.user_agent and request.user_agent.string:
                items["ua"] = request.user_agent.string
            level = logging.WARNING if status >= 500 else logging.INFO
            cls._log(level, f"{request.method} {_format_value(path)} {_format_fields(items.items())}")

        if request.endpoint in cls._security_endpoints:
            event = cls._security_endpoints[request.endpoint]
            if event:
                projects = {key: request.values.get(key) for key in cls._PROJECT_KEYS}
                cls.security(event, level=logging.WARNING if status >= 400 else logging.INFO,
                             status=status, **projects)
        elif status in (401, 403):
            cls.security("access_denied", level=logging.WARNING, status=status,
                         method=request.method, path=request.path)

        return response

    # endregion
