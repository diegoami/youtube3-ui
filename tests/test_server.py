"""The HTTP server, end to end, with dry runs that touch neither network nor account."""

import http.client
import json
import threading
from urllib.parse import quote

import pytest

from conftest import wait_until

from youtube3_ui.server import create_server

VIDEO = "jNQXAC9IVRw"


@pytest.fixture
def app(tmp_path):
    server = create_server(0, tmp_path / "client_secrets.json")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.runner.shutdown()
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def call(server, method, path, body=None, headers=None):
    """(status, body bytes) of one request, as the page would send it."""
    sent = {"X-CSRF-Token": server.token} if method == "POST" else {}
    sent.update(headers or {})
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
    try:
        connection.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=sent)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def finished(server, job_id):
    return json.loads(call(server, "GET", f"/api/jobs/{job_id}")[1])["status"] not in ("queued", "running")


def test_index_carries_the_token_and_assets_are_served(app):
    status, page = call(app, "GET", "/")
    assert status == 200 and app.token in page.decode() and "__CSRF_TOKEN__" not in page.decode()
    for name in ("app.js", "style.css"):
        assert call(app, "GET", f"/static/{name}")[0] == 200
    assert call(app, "GET", "/static/../server.py")[0] == 404
    assert call(app, "GET", "/static/app.py")[0] == 404


def test_other_hosts_and_sites_are_refused(app):
    assert call(app, "GET", "/api/status", headers={"Host": "evil.example"})[0] == 403
    assert call(app, "POST", "/api/jobs", {"action": "formats", "params": {}}, headers={"X-CSRF-Token": ""})[0] == 403
    assert call(app, "POST", "/api/jobs", {"action": "formats", "params": {}},
                headers={"Origin": "https://evil.example"})[0] == 403


def test_jobs_are_validated(app):
    def start(action, params):
        return call(app, "POST", "/api/jobs", {"action": action, "params": params})[0]

    assert start("rm -rf", {}) == 400
    assert start("formats", {"video": 5}) == 400
    assert start("formats", {"nope": "x"}) == 400
    assert start("download_video", {"video": "x", "output": "y", "dry_run": "yes"}) == 400
    assert call(app, "POST", "/api/jobs", {"action": "formats", "params": ["video"]})[0] == 400


def test_a_dry_run_job_runs_end_to_end(app, tmp_path):
    status, data = call(app, "POST", "/api/jobs", {"action": "download_video", "params": {
        "video": VIDEO, "output": str(tmp_path / "videos"), "dry_run": True}})
    assert status == 201
    job_id = json.loads(data)["id"]
    wait_until(lambda: finished(app, job_id))
    detail = json.loads(call(app, "GET", f"/api/jobs/{job_id}?since=0&result=1")[1])
    assert detail["status"] == "done"
    assert detail["result"]["text"].startswith(f"Dry run: download https://www.youtube.com/watch?v={VIDEO}")
    assert detail["log"] == [detail["result"]["text"]]
    assert json.loads(call(app, "GET", f"/api/jobs/{job_id}?since={len(detail['log'])}")[1])["log"] == []
    assert "result" not in json.loads(call(app, "GET", f"/api/jobs/{job_id}")[1])
    assert not (tmp_path / "videos").exists()
    assert [job["id"] for job in json.loads(call(app, "GET", "/api/jobs")[1])["jobs"]] == [job_id]


def test_a_failed_job_shows_its_error(app, tmp_path):
    _, data = call(app, "POST", "/api/jobs", {"action": "download_video", "params": {
        "video": "nope", "output": str(tmp_path), "dry_run": True}})
    job_id = json.loads(data)["id"]
    wait_until(lambda: finished(app, job_id))
    detail = json.loads(call(app, "GET", f"/api/jobs/{job_id}?result=1")[1])
    assert detail["status"] == "failed"
    assert detail["error"].startswith("Expected an 11-character")
    assert detail["result"] is None


def test_status_reports_the_configuration(app):
    status, data = call(app, "GET", "/api/status")
    assert status == 200
    assert json.loads(data)["secrets"] == {"path": str(app.secrets_path), "installed": False}


def test_folder_listing(app, tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.mp4").write_bytes(b"x" * 2048)
    status, data = call(app, "POST", "/api/fs/list", {"path": str(tmp_path)})
    listing = json.loads(data)
    assert status == 200 and listing["path"] == str(tmp_path.resolve()) and "missing" not in listing
    assert [(entry["name"], entry["directory"], entry["size"]) for entry in listing["entries"]] == [
        ("sub", True, None), ("a.mp4", False, 2048)]
    assert call(app, "POST", "/api/fs/list", {"path": str(tmp_path / "a.mp4")})[0] == 400
    assert call(app, "POST", "/api/fs/list", {"path": 5})[0] == 400


def test_a_missing_folder_is_reported_and_can_be_created(app, tmp_path):
    target = tmp_path / "new" / "videos"
    status, data = call(app, "POST", "/api/fs/list", {"path": str(target)})
    assert status == 200 and json.loads(data)["missing"] is True and not target.exists()
    status, data = call(app, "POST", "/api/fs/mkdir", {"path": str(target)})
    assert status == 200 and json.loads(data)["path"] == str(target) and target.is_dir()
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert call(app, "POST", "/api/fs/mkdir", {"path": str(tmp_path / "notes.txt")})[0] == 400


def test_a_built_page_is_served_only_with_the_token(app, tmp_path):
    page = tmp_path / "liked.html"
    page.write_text("<h1>Likes</h1>", encoding="utf-8")
    other = tmp_path / "notes.txt"
    other.write_text("private", encoding="utf-8")
    assert call(app, "GET", f"/file?path={quote(str(page))}&token={app.token}") == (200, b"<h1>Likes</h1>")
    assert call(app, "GET", f"/file?path={quote(str(page))}")[0] == 403
    assert call(app, "GET", f"/file?path={quote(str(other))}&token={app.token}")[0] == 404
