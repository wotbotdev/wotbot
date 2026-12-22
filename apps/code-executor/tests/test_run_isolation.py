"""Code of one run cannot reach what other runs and tenants made.

The tests that run code as other Unix users need root with a few
capabilities, as ``deploy/compose.yaml`` grants, and are skipped otherwise.
"""

import asyncio
import json
import os
import pickle
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from code_executor.api.app import app
from code_executor.file_artifacts import FileArtifacts
from code_executor.models import Settings
from code_executor.run_users import FIRST_UID, RunUsers, processes_of
from code_executor.runner import Runner

KEY = {"Authorization": "Bearer isolation"}


def _settings(tmp_path, **values):
    return Settings(
        _env_file=None,
        artifacts_dir=str(tmp_path / "artifacts"),
        internal_api_key="isolation",
        execution_timeout_seconds=30,
        **values,
    )


@pytest.mark.needs_root
def test_code_cannot_reach_what_another_run_made_or_still_runs(tmp_path, with_runner):
    root = tmp_path / "artifacts"

    async def exercise(runner):
        made = await runner.execute(
            "victim",
            "save_artifact('secret', filename='secret.csv')\n"
            "plt.plot([1, 2]); plt.show()\n"
            "rows = ['secret']",
            owner="alpha",
        )
        assert made["ok"], made
        file_id, image = made["files"][0]["id"], made["images"][0]
        saved = next((root / ".data").glob("*/*/*.pkl"))
        working = asyncio.create_task(
            runner.execute(
                "victim",
                "import time\n"
                "open('/tmp/victim.txt', 'w').write('secret')\n"
                "time.sleep(2); print('done')",
                owner="alpha",
            )
        )
        while not os.path.exists("/tmp/victim.txt"):
            await asyncio.sleep(0.05)
        [(_, victim)] = runner._running.values()
        # Even an attacker that learned the names gets nowhere.
        attack = f"""
import os
def attempt(name, action):
    try:
        action()
        print(name, 'ALLOWED')
    except OSError as exc:
        print(name, type(exc).__name__)
root = {str(root)!r}
for path in (root, root + '/.files', root + '/.manifests', root + '/.staging',
             root + '/.owners', root + '/.data'):
    attempt('list', lambda: os.listdir(path))
for path in (root + '/.files/{file_id}', root + '/{image}', {str(saved)!r},
             '/tmp/victim.txt'):
    attempt('read', lambda: open(path).read())
    attempt('write', lambda: open(path, 'a').write('x'))
    attempt('delete', lambda: os.remove(path))
attempt('plant', lambda: open(root + '/planted.html', 'w'))
attempt('signal', lambda: os.kill({victim.pid}, 9))
attempt('memory', lambda: open('/proc/{victim.pid}/mem'))
attempt('loader', lambda: os.kill({runner._loader.pid}, 9))
"""
        probe = await runner.execute("attacker", attack, owner="beta")
        assert probe["ok"], probe
        assert "ALLOWED" not in probe["stdout"], probe["stdout"]
        assert probe["stdout"].count("PermissionError") == 22, probe["stdout"]
        assert (await working)["stdout"] == "done\n"
        store = FileArtifacts(runner._settings)
        assert store.path(file_id).read_bytes() == b"secret"
        assert store.path(image).stat().st_size > 0

    with_runner(exercise, isolate_sessions=True)


@pytest.mark.needs_root
def test_a_run_leaves_nothing_behind(with_runner):
    async def exercise(runner):
        result = await runner.execute(
            "chat",
            "import os, subprocess\n"
            "open('/tmp/left-over', 'w').close()\n"
            "subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
            "status = open('/proc/self/status').read()\n"
            "print(os.getuid(), os.getcwd(), status.split('CapEff:')[1].split()[0])",
        )
        uid, home, capabilities = result["stdout"].split()
        assert int(uid) >= FIRST_UID
        assert int(capabilities, 16) == 0
        assert processes_of(int(uid)) == []
        assert not os.path.exists(home)
        assert not os.path.exists("/tmp/left-over")

    with_runner(exercise, isolate_sessions=True)


@pytest.mark.needs_root
def test_restart_locks_up_what_earlier_versions_left_readable(tmp_path, with_runner):
    root = tmp_path / "artifacts"
    (root / ".staging" / uuid4().hex).mkdir(parents=True)
    (root / "old.png").write_bytes(b"old")
    (root / "old.png").chmod(0o644)

    async def exercise(runner):
        assert (root / "old.png").stat().st_mode & 0o777 == 0o600
        assert list((root / ".staging").iterdir()) == []

    with_runner(exercise, isolate_sessions=True)


def test_isolation_refuses_to_start_without_the_rights_for_it(tmp_path):
    with (
        patch("code_executor.runner.can_isolate", return_value=False),
        pytest.raises(RuntimeError, match="ISOLATE_SESSIONS"),
    ):
        Runner(_settings(tmp_path, isolate_sessions=True))


@pytest.mark.needs_root
def test_users_are_not_reused_while_a_run_has_them(tmp_path):
    users = RunUsers(tmp_path / "runs")
    first = users.acquire()
    with patch("code_executor.run_users.LAST_UID", first.uid + 1):
        second = users.acquire()
        assert second.uid == first.uid + 1
        with pytest.raises(RuntimeError):
            users.acquire()
        users.release(first)
        assert users.acquire().uid == first.uid


# -- what a run reports is not trusted ------------------------------------------


def test_the_server_does_not_unpickle_what_code_writes_to_its_pipe(
    tmp_path, with_runner
):
    marker = tmp_path / "ran-in-server"
    payload = pickle.dumps(_Exploit(str(marker)))

    async def exercise(runner):
        result = await runner.execute(
            "pipe",
            "import gc, os\n"
            "from multiprocessing.connection import Connection\n"
            "conns = [o for o in gc.get_objects() if isinstance(o, Connection)\n"
            "         and o.readable and o.writable]\n"
            "assert conns\n"
            f"for conn in conns:\n    conn.send_bytes({payload!r})",
        )
        assert result["ok"] is False
        assert "ended unexpectedly" in result["error"]
        assert (await runner.execute("pipe", "print(1)"))["ok"]

    with_runner(exercise)
    assert not marker.exists()


class _Exploit:
    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return (os.mkdir, (self.path,))


@pytest.fixture
def store(tmp_path):
    return FileArtifacts(_settings(tmp_path))


def test_publication_takes_only_new_regular_files(store, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("server secret")
    run = uuid4().hex
    store.prepare_stage(run)
    stage = store.stage_dir(run)

    def manifest(name):
        (stage / f".manifest-{name}").write_text(json.dumps({"id": name}))

    (stage / "link.txt").symlink_to(outside)
    (stage / "hard.txt").hardlink_to(outside)
    (stage / "directory").mkdir()
    for name in ("link.txt", "hard.txt", "directory"):
        manifest(name)
        with pytest.raises(ValueError, match="regular files"):
            store.publish(run, [{"id": name}])
    assert list((store.root / ".files").iterdir()) == []
    assert outside.read_text() == "server secret"

    staged = store.save(run, "mine", filename="a.txt")
    store.publish(run, [staged], owner="alpha")
    (stage / staged["id"]).write_text("replaced")
    manifest(staged["id"])
    with pytest.raises(ValueError, match="already exists"):
        store.publish(run, [staged], owner="beta")
    assert store.path(staged["id"]).read_text() == "mine"
    assert store.owner(staged["id"]) == "alpha"


def test_previews_publish_only_names_the_executor_makes(store):
    run = uuid4().hex
    store.prepare_stage(run)
    (store.stage_dir(run) / "index.html").write_text("<script>")
    for name in ("index.html", "../escape.png", ".owners", 7):
        with pytest.raises(ValueError, match="Invalid"):
            store.publish_previews(run, [name])


def test_artifacts_are_served_to_their_owner_only(tmp_path):
    settings = _settings(tmp_path)
    store = FileArtifacts(settings)
    run = uuid4().hex
    staged = store.save(run, "a,b", filename="a.csv")
    file_id = store.publish(run, [staged], owner="alpha")[0]["id"]
    (store.root / "old.png").write_bytes(b"from before tenants")
    image, chart = f"{uuid4()}.png", f"{uuid4()}.json"
    (store.stage_dir(run) / image).write_bytes(b"preview")
    (store.stage_dir(run) / chart).write_bytes(b'{"data":[]}')
    store.publish_previews(run, [image, chart], owner="alpha")
    with (
        patch("code_executor.api.app.Settings", return_value=settings),
        TestClient(app) as client,
    ):

        def status(path, owner=None):
            headers = KEY | ({"X-Artifact-Owner": owner} if owner is not None else {})
            return client.get(f"/artifacts/{path}", headers=headers).status_code

        for name in (file_id, image, chart):
            assert status(name, "alpha") == 404
            assert status(f"{name}/owner", "alpha") == 404
            for suffix in ("metadata", "content"):
                path = f"{name}/{suffix}"
                assert status(path, "alpha") == 200
                assert status(path, "beta") == 404
                assert status(path, "default") == 404
                assert status(path, "") == 404
                assert status(path) == 200
        assert status("old.png/content", "default") == 200
        assert status("old.png/content", "alpha") == 404
        for name, kind, expected in (
            (image, "image", b"preview"),
            (chart, "plotly", b'{"data":[]}'),
        ):
            headers = KEY | {"X-Artifact-Owner": "alpha"}
            assert (
                client.get(f"/artifacts/{name}/metadata", headers=headers).json()[
                    "kind"
                ]
                == kind
            )
            assert (
                client.get(f"/artifacts/{name}/content", headers=headers).content
                == expected
            )


def test_owner_records_go_with_their_artifacts(store):
    run = uuid4().hex
    staged = store.save(run, "x", filename="x.txt")
    store.publish(run, [staged], owner="alpha")
    image = f"{uuid4()}.png"
    (store.stage_dir(run) / image).write_bytes(b"x")
    store.publish_previews(run, [image], owner="alpha")
    store.cleanup()
    assert len(list((store.root / ".owners").iterdir())) == 2
    (store.root / image).unlink()
    os.utime(store.path(staged["id"]), (1, 1))
    store.cleanup()
    assert list((store.root / ".owners").iterdir()) == []
