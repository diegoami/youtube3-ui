"""The local web server: the page, a JSON API and the job list.

It listens on the loopback interface only. Every request must carry the
port it was served on in its Host header, and every POST the page's token,
so that no other site can make the browser run jobs or read files.
"""

from __future__ import annotations

import hmac
import inspect
import json
import os
import re
import secrets
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, actions
from .jobs import JobRunner

STATIC = Path(__file__).parent / "static"
MAX_BODY = 8 * 1024 * 1024
MAX_ENTRIES = 2000
CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
# The page has no inline scripts or styles, so it needs no exceptions.
POLICY = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
          "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class Rejected(Exception):
    """A request that is answered with an error status and a message."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def list_folder(path) -> dict:
    """The directories and files of a folder, for the Files tab.

    A folder that does not exist is not an error: it is reported as missing,
    so that the page can offer to create it.
    """
    folder = Path(path).expanduser() if path else Path.home()
    resolved = folder.resolve()
    listing = {"path": str(resolved), "parent": str(resolved.parent), "entries": [], "total": 0}
    if not folder.exists():
        return {**listing, "missing": True}
    if not folder.is_dir():
        raise ValueError(f"{folder}: not a folder")
    entries = []
    with os.scandir(folder) as found:
        for entry in found:
            try:
                info = entry.stat()
                directory = entry.is_dir()
            except OSError:
                continue
            entries.append({"name": entry.name, "directory": directory,
                            "size": None if directory else info.st_size, "modified": info.st_mtime})
    entries.sort(key=lambda entry: (not entry["directory"], entry["name"].lower()))
    return {**listing, "entries": entries[:MAX_ENTRIES], "total": len(entries)}


def make_folder(path) -> dict:
    """Create a folder the user asked for, with its parents, and list it."""
    folder = Path(path).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    return list_folder(folder)


def check_job(action, params) -> None:
    """Reject an action, or parameters, that a job could not run."""
    if not isinstance(action, str) or action not in actions.ACTIONS:
        raise ValueError(f"{action!r}: unknown action")
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    signature = inspect.signature(actions.ACTIONS[action])
    try:
        bound = signature.bind(**params)
    except TypeError as error:
        raise ValueError(str(error)) from None
    expected = {"str": (str, "text"), "bool": (bool, "true or false"), "dict": (dict, "an object")}
    for name, value in bound.arguments.items():
        kind = signature.parameters[name].annotation
        if kind in expected and not isinstance(value, expected[kind][0]):
            raise ValueError(f"{name}: expected {expected[kind][1]}")


class Handler(BaseHTTPRequestHandler):
    server_version = f"youtube3-ui/{__version__}"
    sys_version = ""

    def do_GET(self):
        self._serve(self._get)

    def do_POST(self):
        self._serve(self._post, read_body=True)

    def log_message(self, format, *args):
        if self.server.verbose:
            super().log_message(format, *args)

    # Routing

    def _serve(self, route, read_body=False):
        try:
            body = self._body() if read_body else b""
            if self.headers.get("Host", "") not in self.server.allowed_hosts:
                raise Rejected(HTTPStatus.FORBIDDEN, "This address is not served here.")
            route(body)
        except Rejected as error:
            self._json({"error": error.message}, error.status)
        except Exception:
            traceback.print_exc()
            self._json({"error": "Internal error; see the terminal running the UI."},
                       HTTPStatus.INTERNAL_SERVER_ERROR)

    def _get(self, body):
        url = urlsplit(self.path)
        path = url.path
        if path == "/":
            page = (STATIC / "index.html").read_text(encoding="utf-8")
            self._send(page.replace("__CSRF_TOKEN__", self.server.token).encode("utf-8"),
                       "text/html; charset=utf-8", headers={"Content-Security-Policy": POLICY})
        elif path.startswith("/static/"):
            self._static(path.removeprefix("/static/"))
        elif path == "/api/status":
            self._json(actions.status(self.server.secrets_path))
        elif path == "/api/jobs":
            self._json({"jobs": [job.summary() for job in self.server.runner.list()]})
        elif path == "/file":
            self._file(parse_qs(url.query))
        elif match := re.fullmatch(r"/api/jobs/([\w-]+)", path):
            self._job(match.group(1), parse_qs(url.query))
        elif path == "/favicon.ico":
            self._send(b"", "image/x-icon", HTTPStatus.NO_CONTENT)
        else:
            raise Rejected(HTTPStatus.NOT_FOUND, "Not found.")

    def _post(self, body):
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.server.allowed_origins:
            raise Rejected(HTTPStatus.FORBIDDEN, "This request came from another site.")
        if not hmac.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), self.server.token.encode()):
            raise Rejected(HTTPStatus.FORBIDDEN, "This request is not from this page; reload the page.")
        path = urlsplit(self.path).path
        if path == "/api/jobs":
            data = self._decoded(body)
            action, params = data.get("action"), data.get("params") or {}
            try:
                check_job(action, params)
            except ValueError as error:
                raise Rejected(HTTPStatus.BAD_REQUEST, str(error)) from None
            self._json(self.server.runner.start(action, params).summary(), HTTPStatus.CREATED)
        elif path in ("/api/fs/list", "/api/fs/mkdir"):
            folder = self._decoded(body).get("path") or ""
            if not isinstance(folder, str):
                raise Rejected(HTTPStatus.BAD_REQUEST, "path: expected text")
            try:
                self._json(make_folder(folder) if path.endswith("mkdir") else list_folder(folder))
            except (OSError, ValueError) as error:
                raise Rejected(HTTPStatus.BAD_REQUEST, str(error)) from None
        elif match := re.fullmatch(r"/api/jobs/([\w-]+)/cancel", path):
            job = self.server.runner.cancel(match.group(1))
            if job is None:
                raise Rejected(HTTPStatus.NOT_FOUND, "No such job.")
            self._json(job.summary())
        else:
            raise Rejected(HTTPStatus.NOT_FOUND, "Not found.")

    # Handlers

    def _static(self, name):
        if not re.fullmatch(r"[\w-]+\.(css|js|svg)", name):
            raise Rejected(HTTPStatus.NOT_FOUND, "Not found.")
        path = STATIC / name
        if not path.is_file():
            raise Rejected(HTTPStatus.NOT_FOUND, "Not found.")
        self._send(path.read_bytes(), CONTENT_TYPES[path.suffix])

    def _job(self, job_id, query):
        job = self.server.runner.get(job_id)
        if job is None:
            raise Rejected(HTTPStatus.NOT_FOUND, "No such job.")
        try:
            since = max(0, int(query.get("since", ["0"])[0]))
        except ValueError:
            since = 0
        detail = job.summary()
        detail["log"] = job.log[max(0, since - job.dropped):]
        if query.get("result") == ["1"]:
            detail["result"] = job.result
        self._json(detail)

    def _file(self, query):
        """Serve a page this UI built; any other local file is refused."""
        if not hmac.compare_digest(query.get("token", [""])[0].encode(), self.server.token.encode()):
            raise Rejected(HTTPStatus.FORBIDDEN, "This link is not from this page; reload the page.")
        path = Path(query.get("path", [""])[0]).expanduser()
        if path.suffix.lower() != ".html" or not path.is_file():
            raise Rejected(HTTPStatus.NOT_FOUND, "No such page.")
        self._send(path.read_bytes(), "text/html; charset=utf-8")

    # Reading and answering

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0 or length > MAX_BODY:
            raise Rejected(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "The request is too large.")
        return self.rfile.read(length) if length else b""

    def _decoded(self, body):
        try:
            data = json.loads(body)
        except ValueError:
            raise Rejected(HTTPStatus.BAD_REQUEST, "The request is not valid JSON.") from None
        if not isinstance(data, dict):
            raise Rejected(HTTPStatus.BAD_REQUEST, "The request must be a JSON object.")
        return data

    def _json(self, data, status=HTTPStatus.OK):
        self._send(json.dumps(data, default=str).encode("utf-8"), "application/json; charset=utf-8", status)

    def _send(self, data, content_type, status=HTTPStatus.OK, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if data:
            self.wfile.write(data)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, secrets_path, verbose=False):
        super().__init__(("127.0.0.1", port), Handler)
        self.secrets_path = Path(secrets_path)
        self.verbose = verbose
        self.token = secrets.token_urlsafe(32)
        self.allowed_hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        self.allowed_origins = {f"http://{host}" for host in self.allowed_hosts}
        self.runner = JobRunner()


def create_server(port, secrets_path, verbose=False) -> Server:
    """A server on port, or on the next free port after it; port 0 picks any."""
    if not 0 <= port <= 65535:
        raise SystemExit(f"{port}: a port is between 0 and 65535")
    last = None
    for candidate in range(port, port + 20) if port else [0]:
        try:
            return Server(candidate, secrets_path, verbose)
        except OSError as error:
            last = error
    raise SystemExit(f"Could not listen on port {port}: {last}")
