import asyncio
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.testclient import TestClient

import wotbot.api.main as wotbot_app
from wotbot.core.settings import Settings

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

    def test_health_route(self) -> None:
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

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
                self.assertIsNone(wotbot_app.app.state.graph)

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

    def test_legacy_artifact_proxies_are_not_exposed(self) -> None:
        for path in ("/api/artifacts/chart.png", "/api/internal/artifacts/chart.json"):
            self.assertEqual(self.client.get(path).status_code, 404, path)


if __name__ == "__main__":
    unittest.main()
