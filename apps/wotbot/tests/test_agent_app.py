import asyncio
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.testclient import TestClient

import wotbot.api.main as wotbot_app
from wotbot.core.settings import Settings
from wotbot.threads.store import ThreadAccess

pytestmark = pytest.mark.usefixtures("offline_tenant_policy")


@asynccontextmanager
async def _noop_lifespan(_app):
    yield


class AgentAppRoutesTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._original_lifespan_context = wotbot_app.app.router.lifespan_context
        wotbot_app.app.router.lifespan_context = _noop_lifespan

    @classmethod
    def tearDownClass(cls) -> None:
        wotbot_app.app.router.lifespan_context = cls._original_lifespan_context

    def setUp(self) -> None:
        self._original_app_state = dict(wotbot_app.app.state._state)
        self.client = TestClient(wotbot_app.app)

    def tearDown(self) -> None:
        self.client.close()
        wotbot_app.app.state._state.clear()
        wotbot_app.app.state._state.update(self._original_app_state)

    def _set_settings(self, settings: Settings) -> None:
        wotbot_app.app.state.agent_settings = settings

    def test_health_route(self) -> None:
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_ag_ui_routes_are_removed(self) -> None:
        self.assertEqual(self.client.get("/ag-ui/health").status_code, 404)
        self.assertEqual(self.client.post("/ag-ui", json={}).status_code, 404)

    def test_lifespan_exposes_compiled_graph(self) -> None:
        class FakeGraph:
            def __init__(self) -> None:
                self.configs: list[dict] = []

            def with_config(self, **config):
                self.configs.append(config)
                return self

        class FakeSaverContext:
            async def __aenter__(self):
                return fake_saver

            async def __aexit__(self, *_args):
                return False

        fake_saver = object()
        fake_graph = FakeGraph()
        fake_settings = Settings(
            agent_handoff_enabled=True,
            agent_system_prompt_extra="deployment guidance",
            a2a_enabled=False,
            mcp_enabled=False,
        )
        fake_job_service = AsyncMock()

        async def exercise() -> None:
            with (
                patch.object(wotbot_app, "AgentSettings", return_value=fake_settings),
                patch.object(wotbot_app, "init_db"),
                patch.object(wotbot_app, "get_registry_settings"),
                patch.object(wotbot_app, "get_connection_pool", return_value=object()),
                patch.object(wotbot_app, "start_backend_runtime", AsyncMock()),
                patch.object(wotbot_app, "shutdown_backend_runtime", AsyncMock()),
                patch.object(wotbot_app, "make_llm", return_value=object()),
                patch.object(
                    wotbot_app,
                    "_checkpoint_saver_context",
                    return_value=FakeSaverContext(),
                ),
                patch.object(wotbot_app, "build_graph", return_value=fake_graph) as build_graph,
                patch.object(wotbot_app, "JobService", return_value=fake_job_service),
                patch.object(wotbot_app, "set_active_job_service"),
            ):
                async with wotbot_app.lifespan(wotbot_app.app):
                    self.assertIs(wotbot_app.app.state.graph, fake_graph)
                    self.assertIs(wotbot_app.app.state.checkpointer, fake_saver)
                    self.assertIs(wotbot_app.app.state.agent_settings, fake_settings)
                    self.assertIs(build_graph.call_args.kwargs["checkpointer"], fake_saver)
                    self.assertTrue(build_graph.call_args.kwargs["handoff_enabled"])
                    self.assertEqual(
                        build_graph.call_args.kwargs["agent_system_prompt_extra"],
                        "deployment guidance",
                    )
                    fake_job_service.start.assert_awaited_once()
                fake_job_service.stop.assert_awaited_once()

        asyncio.run(exercise())

    def test_configure_logging_forces_uvicorn_logging_setup(self) -> None:
        loggers: dict[str | None, Mock] = {}

        def fake_get_logger(name: str | None = None) -> Mock:
            logger = Mock()
            loggers[name] = logger
            return logger

        with (
            patch.object(wotbot_app.logging, "basicConfig") as basic_config,
            patch.object(wotbot_app.logging, "getLogger", side_effect=fake_get_logger),
        ):
            wotbot_app.configure_logging("DEBUG")

        basic_config.assert_called_once_with(
            level="DEBUG",
            format=wotbot_app.LOG_FORMAT,
            force=True,
        )
        for logger_name in ("wotbot", "uvicorn", "uvicorn.error", "uvicorn.access"):
            loggers[logger_name].setLevel.assert_called_once_with("DEBUG")

    @patch(
        "wotbot.threads.access.get_thread_access",
        return_value=ThreadAccess("chat", "default", None),
    )
    def test_livekit_token_endpoint_reports_disabled_when_unconfigured(self, _access) -> None:
        self._set_settings(Settings(internal_api_key="test-internal-key"))

        response = self.client.post(
            "/media/livekit/token",
            json={"threadId": "thread-a"},
            headers={"Authorization": "Bearer test-internal-key"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"enabled": False})

    def test_legacy_media_endpoints_are_removed(self) -> None:
        self._set_settings(Settings(internal_api_key="test-internal-key"))

        rtc_response = self.client.get(
            "/media/rtc-configuration",
            headers={"Authorization": "Bearer test-internal-key"},
        )
        offer_response = self.client.post(
            "/media/webrtc/offer",
            json={},
            headers={"Authorization": "Bearer test-internal-key"},
        )

        self.assertEqual(rtc_response.status_code, 404)
        self.assertEqual(offer_response.status_code, 404)

    @patch(
        "wotbot.threads.access.get_thread_access",
        return_value=ThreadAccess("chat", "default", None),
    )
    def test_livekit_token_endpoint_creates_connection_details(self, _access) -> None:
        class FakeLiveKitDetails:
            def as_response(self):
                return {
                    "enabled": True,
                    "url": "ws://livekit:7880",
                    "token": "token-a",
                    "room": "wotbot-thread-a",
                    "participantIdentity": "web-a",
                    "agentName": "wotbot",
                    "expiresInSeconds": 600,
                }

        settings = Settings(
            internal_api_key="test-internal-key",
            livekit_url="ws://livekit:7880",
            livekit_public_url="ws://localhost:7880",
            livekit_api_key="devkey",
            livekit_api_secret="secret",
        )
        self._set_settings(settings)

        with patch(
            "wotbot.media.routes.create_livekit_connection_details",
            return_value=FakeLiveKitDetails(),
        ) as create_details:
            response = self.client.post(
                "/media/livekit/token",
                json={"threadId": "thread-a"},
                headers={"Authorization": "Bearer test-internal-key"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token"], "token-a")
        create_details.assert_called_once_with(settings, thread_id="thread-a")

    @patch(
        "wotbot.threads.access.get_thread_access",
        return_value=ThreadAccess("chat", "default", None),
    )
    def test_livekit_dispatch_endpoint_dispatches_agent(self, _access) -> None:
        settings = Settings(
            internal_api_key="test-internal-key",
            livekit_url="ws://livekit:7880",
            livekit_api_key="devkey",
            livekit_api_secret="secret",
        )
        self._set_settings(settings)

        with patch("wotbot.media.routes.dispatch_livekit_agent") as dispatch_agent:
            response = self.client.post(
                "/media/livekit/dispatch",
                json={
                    "room": "wotbot-thread-a-session-a",
                    "threadId": "thread-a",
                    "participantIdentity": "web-a",
                },
                headers={"Authorization": "Bearer test-internal-key"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"enabled": True, "dispatched": True})
        dispatch_agent.assert_awaited_once_with(
            settings,
            room="wotbot-thread-a-session-a",
            thread_id="thread-a",
            participant_identity="web-a",
        )

    def test_delete_thread_retains_metadata_and_checkpoints_if_executor_is_unavailable(self):
        import httpx

        self._set_settings(Settings(internal_api_key="test-internal-key"))
        saver = AsyncMock()
        wotbot_app.app.state.checkpointer = saver
        with (
            patch(
                "wotbot.threads.access.get_thread_access",
                return_value=ThreadAccess("chat", "default", None),
            ),
            patch("wotbot.threads.routes.delete_thread_metadata") as delete,
            patch(
                "wotbot.clients.code_executor.CodeExecutorClient.delete_session",
                side_effect=httpx.ConnectError("unavailable"),
            ),
        ):
            response = self.client.delete(
                "/threads/thread-a", headers={"Authorization": "Bearer test-internal-key"}
            )
        self.assertEqual(response.status_code, 503)
        delete.assert_not_called()
        saver.adelete_thread.assert_not_awaited()

    def test_delete_thread_removes_langgraph_checkpoint_rows(self) -> None:
        class FakeCheckpointer:
            def __init__(self) -> None:
                self.deleted_threads: list[str] = []

            async def adelete_thread(self, thread_id: str) -> None:
                self.deleted_threads.append(thread_id)

        fake_checkpointer = FakeCheckpointer()
        self._set_settings(Settings(internal_api_key="test-internal-key"))
        wotbot_app.app.state.checkpointer = fake_checkpointer

        with (
            patch(
                "wotbot.threads.access.get_thread_access",
                return_value=ThreadAccess("chat", "default", None),
            ),
            patch("wotbot.threads.routes.delete_thread_metadata", return_value=True),
            patch(
                "wotbot.clients.code_executor.CodeExecutorClient.delete_session", AsyncMock()
            ) as delete_session,
        ):
            response = self.client.delete(
                "/threads/thread-a",
                headers={"Authorization": "Bearer test-internal-key"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"ok": True, "thread_id": "thread-a", "deleted": True},
        )
        self.assertEqual(fake_checkpointer.deleted_threads, ["thread-a"])
        # The chat's code session ends with it (the UI no longer reaches the executor).
        delete_session.assert_awaited_once_with("thread-a")

    def test_artifacts_reach_the_ui_through_wotbot(self) -> None:
        class Upstream:
            status_code = 200
            headers = {"content-type": "image/png", "x-artifact-sha256": "abc", "server": "x"}

            async def aiter_raw(self):
                yield b"\x89PNG"

        class FakeExecutor:
            requested: list[str] = []

            def __init__(self, _settings) -> None:
                pass

            @asynccontextmanager
            async def stream_artifact_view(self, artifact_id: str):
                FakeExecutor.requested.append(artifact_id)
                yield Upstream()

        self._set_settings(Settings(internal_api_key="test-internal-key"))
        headers = {"Authorization": "Bearer test-internal-key"}
        with patch("wotbot.api.artifacts.CodeExecutorClient", FakeExecutor):
            response = self.client.get("/api/artifacts/chart-1.png", headers=headers)
            invalid = self.client.get("/api/artifacts/..%2Fsecret", headers=headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"\x89PNG")
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.headers["x-artifact-sha256"], "abc")
        self.assertNotIn("server", response.headers)
        self.assertEqual(FakeExecutor.requested, ["chart-1.png"])
        self.assertIn(invalid.status_code, (400, 404))

    def test_panel_hosts_load_documents_of_active_tenants_by_id_alone(self) -> None:
        from wotbot.tenants.context import current_tenant_id
        from wotbot.tenants.policy import Policy

        html = {"content-type": "text/html; charset=utf-8"}
        artifacts = {
            "chart.json": ("alpha", html),
            "export.html": ("alpha", html | {"content-disposition": "attachment"}),
            "image.png": ("alpha", {"content-type": "image/png"}),
            "paused.json": ("paused", html),
        }
        read_as: list[str] = []

        class FakeExecutor:
            def __init__(self, _settings) -> None:
                pass

            async def artifact_owner(self, artifact_id: str):
                return artifacts.get(artifact_id, (None,))[0]

            @asynccontextmanager
            async def stream_artifact_view(self, artifact_id: str):
                read_as.append(current_tenant_id())

                async def content():
                    yield b"<html>"

                yield Mock(status_code=200, headers=artifacts[artifact_id][1], aiter_raw=content)

        settings = Settings(internal_api_key="test-internal-key")
        self._set_settings(settings)
        wotbot_app.app.state.settings = settings
        headers = {"Authorization": "Bearer test-internal-key"}

        def load(tenant_id, _factory=None):
            return Policy(tenant_id, status="suspended" if tenant_id == "paused" else "active")

        with (
            patch("wotbot.api.artifacts.CodeExecutorClient", FakeExecutor),
            patch("wotbot.tenants.policy.load_policy", load),
        ):

            def get(artifact_id: str, **kwargs):
                return self.client.get(f"/api/internal/artifacts/{artifact_id}", **kwargs)

            chart = get("chart.json", headers=headers)
            self.assertEqual((chart.status_code, chart.content), (200, b"<html>"))
            self.assertEqual(read_as, ["alpha"])
            for other in ("export.html", "image.png", "paused.json", "missing.json"):
                self.assertEqual(get(other, headers=headers).status_code, 404, other)
            # Neither a browser nor a session gets in here.
            self.assertEqual(get("chart.json").status_code, 401)
            session = {"Authorization": "Bearer wbs_session"}
            self.assertEqual(get("chart.json", headers=session).status_code, 401)


if __name__ == "__main__":
    unittest.main()
