"""Exercise the execution contract through HTTP and real runs."""

import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from code_executor.api.app import app
from code_executor.file_artifacts import FileArtifacts
from code_executor.models import Settings

HEADERS = {"Authorization": "Bearer test-execution"}


@pytest.fixture
def api(tmp_path):
    def start(**values):
        settings = Settings(
            _env_file=None,
            artifacts_dir=str(tmp_path / "artifacts"),
            internal_api_key="test-execution",
            wotbot_url="http://wotbot.invalid",
            execution_timeout_seconds=20,
            **values,
        )
        stack.enter_context(
            patch("code_executor.api.app.Settings", return_value=settings)
        )
        return stack.enter_context(TestClient(app, headers=HEADERS))

    with ExitStack() as stack:
        yield start


def test_failed_run_reports_status_actions_and_what_is_still_saved(tmp_path, api):
    client = api()

    def execute(code):
        response = client.post("/execute", json={"session_id": "chat", "code": code})
        assert response.status_code == 200, response.text
        return response.json()

    initial = execute("rows = [1]; print('Error: example text')")
    assert initial["ok"] is True
    assert initial["error"] is None
    assert initial["saved_data"]["rows"]["type"] == "list[1]"

    # Record a simulated completed action without contacting a device.
    failed = execute(
        "rows = load('rows'); rows.append(2); transient = [1]\n"
        "wot._record_call({'type': 'invoke_action', 'thing_id': 'urn:test:device', "
        "'name': 'toggle', 'ok': True})\n"
        "plt.plot([1, 2]); plt.show()\n"
        "print('x' * 3000)\n"
        "raise ValueError('after action')\n"
    )
    assert failed["ok"] is False
    assert failed["saved_data"] == initial["saved_data"]
    assert failed["saved_data_until"] > initial["saved_data_until"]
    assert failed["error"] == "ValueError: after action"
    assert "ValueError" not in failed["stdout"]
    assert failed["wot_calls"][0]["name"] == "toggle"
    for key in ("images", "plotly"):
        assert failed[key] == []
    assert list((tmp_path / "artifacts").glob("*.png")) == []

    after = execute("print(load('rows'))")
    assert after["stdout"] == "[1]\n"
    assert after["wot_calls"] == []

    exported = execute(
        "save_artifact('column\\r\\nvalue\\r\\n', filename='data.csv', mime_type='text/csv')"
    )
    assert exported["ok"] is True
    assert exported["stdout"] == ""
    descriptor = exported["files"][0]
    downloaded = client.get(f"/artifacts/{descriptor['id']}/content")
    assert downloaded.content == b"column\r\nvalue\r\n"
    assert hashlib.sha256(downloaded.content).hexdigest() == descriptor["sha256"]

    assert client.delete("/sessions/chat").status_code == 200
    assert execute("print(1)")["saved_data"] == {}


def test_a_busy_executor_refuses_without_running_anything(tmp_path, api):
    client = api(max_concurrent_runs=2, reserved_handler_runs=1, run_wait_seconds=0.2)
    marker = tmp_path / "ran"

    def execute(session_id, code):
        body = {"session_id": session_id, "code": code}
        return client.post("/execute", json=body)

    with ThreadPoolExecutor() as threads:
        long = threads.submit(execute, "long", "import time; time.sleep(2)")
        while client.get("/health").json()["active_runs"] == 0:
            time.sleep(0.05)
        refused = execute("other", f"open({str(marker)!r}, 'w')")
        assert refused.status_code == 429
        assert "Nothing was run" in refused.json()["detail"]
        # A virtual Thing still answers.
        assert execute(None, "print(1)").json()["stdout"] == "1\n"
        assert long.result().json()["ok"] is True
    assert not marker.exists()
    assert execute("other", "print(2)").json()["ok"] is True


@pytest.mark.parametrize(
    "filename,content,mime_type",
    [
        ("data.json", b'{"a":1}', "application/json"),
        ("page.html", b"<script>doSomething()</script>", "text/html"),
        ("binary.bin", bytes(range(256)), "application/octet-stream"),
        ("empty.csv", b"", "text/csv"),
    ],
)
def test_file_routes_preserve_bytes_authentication_and_expiry(
    tmp_path, filename, content, mime_type
):
    settings = Settings(
        _env_file=None,
        artifacts_dir=str(tmp_path),
        internal_api_key="artifact-test",
        file_artifacts_ttl_seconds=60,
    )
    store = FileArtifacts(settings)
    execution_id = uuid4().hex
    staged = store.save(execution_id, content, filename=filename, mime_type=mime_type)
    descriptor = store.publish(execution_id, [staged])[0]
    store.discard(execution_id)
    artifact_id = descriptor["id"]
    path = store.path(artifact_id)
    original_mtime = path.stat().st_mtime
    headers = {"Authorization": "Bearer artifact-test"}
    with (
        patch("code_executor.api.app.Settings", return_value=settings),
        TestClient(app) as client,
    ):
        for suffix in ("/content", "/metadata"):
            assert client.get(f"/artifacts/{artifact_id}{suffix}").status_code == 401
        response = client.get(f"/artifacts/{artifact_id}/content", headers=headers)
        assert response.status_code == 200
        assert response.content == content
        assert response.headers["content-disposition"].startswith("attachment;")
        assert response.headers["x-artifact-sha256"] == descriptor["sha256"]
        assert response.headers["x-artifact-expires-at"] == descriptor["expires_at"]
        assert "no-store" in response.headers["cache-control"]
        metadata = client.get(
            f"/artifacts/{artifact_id}/metadata", headers=headers
        ).json()
        assert metadata["filename"] == filename
        assert metadata["size_bytes"] == len(content)
        assert path.stat().st_mtime == original_mtime
        os.utime(path, (time.time() - 61,) * 2)
        for suffix in ("/content", "/metadata"):
            assert (
                client.get(
                    f"/artifacts/{artifact_id}{suffix}", headers=headers
                ).status_code
                == 404
            )
