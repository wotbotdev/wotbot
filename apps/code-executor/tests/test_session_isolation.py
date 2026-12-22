"""Code of one session cannot reach what other sessions and tenants made.

The tests that start sessions as their own Unix users need root with a few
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
from code_executor.session_pool import SessionPool
from code_executor.session_users import SessionUsers, can_isolate, processes_of

KEY = {"Authorization": "Bearer isolation"}
needs_root = pytest.mark.skipif(
    not (can_isolate() and os.path.isdir("/proc")),
    reason="Sessions get their own users only with root on Linux",
)


def _settings(tmp_path, **values):
    return Settings(
        _env_file=None,
        artifacts_dir=str(tmp_path / "artifacts"),
        internal_api_key="isolation",
        execution_timeout_seconds=30,
        **values,
    )


def _with_pool(tmp_path, exercise):
    # Session users pass through the directories above the artifacts.
    for path in (tmp_path, *tmp_path.parents):
        if not path.stat().st_mode & 0o001:
            path.chmod(path.stat().st_mode | 0o011)

    async def run():
        pool = SessionPool(_settings(tmp_path, isolate_sessions=True))
        try:
            return await exercise(pool)
        finally:
            await pool.shutdown_all()

    return asyncio.run(run())


@needs_root
def test_code_cannot_list_read_or_change_what_another_session_made(tmp_path):
    root = tmp_path / "artifacts"

    async def exercise(pool):
        made = await pool.execute(
            "victim",
            "save_artifact('secret', filename='secret.csv')\n"
            "plt.plot([1, 2]); plt.show()\n"
            "open('/tmp/victim.txt', 'w').write('secret')",
            owner="alpha",
        )
        assert made["ok"], made
        file_id, image = made["files"][0]["id"], made["images"][0]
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
             root + '/.owners'):
    attempt('list', lambda: os.listdir(path))
for path in (root + '/.files/{file_id}', root + '/{image}', '/tmp/victim.txt'):
    attempt('read', lambda: open(path).read())
    attempt('write', lambda: open(path, 'a').write('x'))
    attempt('delete', lambda: os.remove(path))
attempt('plant', lambda: open(root + '/planted.html', 'w'))
"""
        probe = await pool.execute("attacker", attack, owner="beta")
        assert probe["ok"], probe
        assert "ALLOWED" not in probe["stdout"], probe["stdout"]
        assert probe["stdout"].count("PermissionError") == 15, probe["stdout"]
        store = FileArtifacts(pool._settings)
        assert store.path(file_id).read_bytes() == b"secret"
        assert store.path(image).stat().st_size > 0

    _with_pool(tmp_path, exercise)


@needs_root
def test_code_cannot_signal_another_session_and_leaves_nothing_behind(tmp_path):
    async def exercise(pool):
        first = await pool.execute("victim", "import os\nprint(os.getpid())")
        victim_uid = pool._sessions["victim"].user.uid
        probe = await pool.execute(
            "attacker",
            "import os, subprocess\n"
            "open('/tmp/left-over', 'w').close()\n"
            "subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
            f"try:\n    os.kill({first['stdout'].strip()}, 9)\n    print('ALLOWED')\n"
            "except PermissionError:\n    print('refused', os.getuid())",
        )
        attacker = pool._sessions["attacker"].user
        assert probe["stdout"].split() == ["refused", str(attacker.uid)]
        assert attacker.uid != victim_uid
        # Its worker and the process it left running.
        assert len(processes_of(attacker.uid)) >= 2

        await pool.shutdown("attacker")
        assert processes_of(attacker.uid) == []
        assert not attacker.home.exists()
        assert not os.path.exists("/tmp/left-over")
        # The other session carries on.
        assert (await pool.execute("victim", "print('here')"))["stdout"] == "here\n"

    _with_pool(tmp_path, exercise)


@needs_root
def test_sessions_keep_their_state_and_their_own_files(tmp_path):
    async def exercise(pool):
        assert (await pool.execute("chat", "value = 41"))["ok"]
        saved = await pool.execute(
            "chat",
            "import tempfile\n"
            "path = tempfile.mkstemp()[1]\n"
            "open(path, 'w').write('kept')\n"
            "fig = __import__('plotly.graph_objects').graph_objects.Figure()\n"
            "fig.show()\n"
            "save_image(b'png')",
        )
        assert saved["ok"], saved
        assert len(saved["plotly"]) == len(saved["images"]) == 1
        result = await pool.execute("chat", "print(value + 1, open(path).read())")
        assert result["stdout"].split() == ["42", "kept"]

    _with_pool(tmp_path, exercise)


@needs_root
def test_restart_locks_up_what_earlier_versions_left_readable(tmp_path):
    root = tmp_path / "artifacts"
    (root / ".staging" / uuid4().hex).mkdir(parents=True)
    (root / "old.png").write_bytes(b"old")
    (root / "old.png").chmod(0o644)

    async def exercise(pool):
        assert (root / "old.png").stat().st_mode & 0o777 == 0o600
        assert list((root / ".staging").iterdir()) == []

    _with_pool(tmp_path, exercise)


def test_isolation_refuses_to_start_without_the_rights_for_it(tmp_path):
    with (
        patch("code_executor.session_pool.can_isolate", return_value=False),
        pytest.raises(RuntimeError, match="ISOLATE_SESSIONS"),
    ):
        SessionPool(_settings(tmp_path, isolate_sessions=True))


@needs_root
def test_users_are_not_reused_while_a_session_has_them(tmp_path):
    users = SessionUsers(tmp_path / "sessions")
    first = users.acquire()
    with patch("code_executor.session_users.LAST_UID", first.uid + 1):
        second = users.acquire()
        assert second.uid == first.uid + 1
        with pytest.raises(RuntimeError):
            users.acquire()
        users.release(first)
        assert users.acquire().uid == first.uid


# -- what a worker reports is not trusted ---------------------------------------


@pytest.mark.skipif(not hasattr(os, "fork"), reason="Workers fork on POSIX")
def test_the_server_does_not_unpickle_what_code_writes_to_its_pipe(tmp_path):
    marker = tmp_path / "ran-in-server"
    payload = pickle.dumps(_Exploit(str(marker)))

    async def run():
        pool = SessionPool(_settings(tmp_path))
        try:
            with pytest.raises(RuntimeError, match="crashed"):
                await pool.execute(
                    "pipe",
                    "import gc, os\n"
                    "from multiprocessing.connection import Connection\n"
                    "conns = [o for o in gc.get_objects() if isinstance(o, Connection)\n"
                    "         and o.readable and o.writable]\n"
                    "assert conns\n"
                    f"for conn in conns:\n    conn.send_bytes({payload!r})",
                )
            # The session starts afresh instead of staying broken.
            assert (await pool.execute("pipe", "print(1)"))["ok"]
        finally:
            await pool.shutdown_all()

    asyncio.run(run())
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
