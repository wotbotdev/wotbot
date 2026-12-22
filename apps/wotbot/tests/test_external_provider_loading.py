"""Deployment-owned discovery provider loading stays explicit and bounded."""

from __future__ import annotations

import os
import sys
import types
import unittest
from importlib.metadata import EntryPoint
from unittest.mock import AsyncMock, patch

from tests.discovery_helpers import ExampleProvider
from wotbot.discovery.errors import SourceProtocolError
from wotbot.discovery.models import SourceDefinition
from wotbot.discovery.providers.public import resolve_private_source, resolve_public_source
from wotbot.discovery.registry import ENTRY_POINT_GROUP, PROVIDERS, load_providers


class DemoProvider(ExampleProvider):
    name = "deployment-test"


class ExternalProviderLoadingTest(unittest.TestCase):
    def setUp(self):
        clean = patch.dict(
            os.environ, WOTBOT_DISCOVERY_PROVIDERS="", WOTBOT_DISCOVERY_PROVIDER_MODULES=""
        )
        clean.start()
        self.addCleanup(clean.stop)
        self.example = EntryPoint(
            name="example", value="tests.discovery_helpers:ExampleProvider", group=ENTRY_POINT_GROUP
        )
        self.broken = EntryPoint(
            name="broken", value="not_installed:Broken", group=ENTRY_POINT_GROUP
        )

    def test_installed_is_not_enabled(self):
        with patch(
            "wotbot.discovery.registry.entry_points", return_value=[self.example, self.broken]
        ):
            self.assertEqual(load_providers(), {})
            os.environ["WOTBOT_DISCOVERY_PROVIDERS"] = "example"
            self.assertEqual(list(load_providers()), ["example"])
            os.environ["WOTBOT_DISCOVERY_PROVIDERS"] = "none"
            os.environ["WOTBOT_DISCOVERY_PROVIDER_MODULES"] = "not_installed:Broken"
            self.assertEqual(load_providers(), {})

    def test_rejects_missing_duplicate_and_misnamed_entry_points(self):
        alias = EntryPoint(name="alias", value=self.example.value, group=ENTRY_POINT_GROUP)
        for selection, entries, message in (
            ("missing", [], "not installed"),
            ("example,example", [self.example], "Duplicate"),
            ("example", [self.example, self.example], "Duplicate"),
            ("alias", [alias], "exports provider"),
            ("example,none", [self.example], "Invalid"),
        ):
            with (
                self.subTest(selection=selection),
                patch("wotbot.discovery.registry.entry_points", return_value=entries),
                self.assertRaisesRegex(ValueError, message),
            ):
                os.environ["WOTBOT_DISCOVERY_PROVIDERS"] = selection
                load_providers()

    def test_loads_one_operator_configured_provider(self) -> None:
        module = types.ModuleType("deployment_test_provider")
        module.DemoProvider = DemoProvider
        with (
            patch.dict(sys.modules, {module.__name__: module}),
            patch.dict(
                os.environ,
                {"WOTBOT_DISCOVERY_PROVIDER_MODULES": "deployment_test_provider:DemoProvider"},
            ),
        ):
            self.assertIsInstance(load_providers()["deployment-test"], DemoProvider)

    def test_rejects_duplicate_provider_name(self) -> None:
        module = types.ModuleType("deployment_test_provider")
        module.DemoProvider = DemoProvider
        with (
            patch.dict(sys.modules, {module.__name__: module}),
            patch.dict(
                os.environ,
                {
                    "WOTBOT_DISCOVERY_PROVIDER_MODULES": "deployment_test_provider:DemoProvider,deployment_test_provider:DemoProvider"
                },
            ),
            self.assertRaisesRegex(ValueError, "Duplicate discovery provider"),
        ):
            load_providers()

    def test_rejects_invalid_module_reference(self) -> None:
        with (
            patch.dict(os.environ, {"WOTBOT_DISCOVERY_PROVIDER_MODULES": "bare_module"}),
            self.assertRaisesRegex(ValueError, "Invalid discovery provider module"),
        ):
            load_providers()


class ProviderDetectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_private_detection_never_falls_back_to_public_detection(self):
        provider = ExampleProvider()
        with (
            patch.dict(PROVIDERS, example=provider, clear=True),
            patch.object(provider, "inspect_public") as public,
        ):
            self.assertEqual(
                await resolve_private_source("https://internal.example"), (None, [], False)
            )
            public.assert_not_called()

    async def test_a_failing_private_probe_does_not_stop_the_next_one(self):
        class First(ExampleProvider):
            name = "first"
            capabilities = ("detect_private",)

        class Second(First):
            name = "second"

        first, second = First(), Second()
        found = SourceDefinition(
            id="test", title="Example", provider="second", network_access="private"
        )
        with (
            patch.dict(PROVIDERS, {"first": first, "second": second}, clear=True),
            patch.object(
                first, "inspect_private", new=AsyncMock(side_effect=SourceProtocolError("no"))
            ),
            patch.object(second, "inspect_private", new=AsyncMock(return_value=found)),
        ):
            self.assertEqual(
                await resolve_private_source("https://internal.example"),
                (found, ["first probe failed: no"], True),
            )

    async def test_detector_cannot_register_a_disabled_provider_or_change_network_mode(self):
        class Detector(ExampleProvider):
            capabilities = ("detect",)

        for name, mode in (("disabled", "public"), ("example", "private")):
            detector = Detector()
            result = SourceDefinition(
                id="test", title="Example", provider=name, network_access=mode
            )
            with (
                patch.dict(PROVIDERS, example=detector, clear=True),
                patch.object(detector, "inspect_public", new=AsyncMock(return_value=result)),
                self.assertRaises(SourceProtocolError),
            ):
                await resolve_public_source("https://data.example")
