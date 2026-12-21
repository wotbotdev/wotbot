import unittest
from types import SimpleNamespace

from wotbot.agent.tool_groups import group_local_tools, partition_registry_tools


def _tool(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name)


class ToolGroupsTestCase(unittest.TestCase):
    def test_partition_registry_tools_uses_explicit_name_groups(self) -> None:
        grouped = partition_registry_tools(
            [
                _tool("registry_health"),
                _tool("things_search"),
                _tool("things_sparql"),
                _tool("things_validate"),
                _tool("things_get"),
                _tool("wot_get_runtime_health"),
                _tool("wot_read_property"),
                _tool("things_upsert"),
                _tool("wot_invoke_action"),
                _tool("wot_write_property"),
                _tool("wot_subscribe_event"),
                _tool("wot_remove_subscription"),
                _tool("unknown_tool"),
            ]
        )

        self.assertEqual(
            [tool.name for tool in grouped.discovery],
            ["registry_health", "things_search", "things_sparql"],
        )
        self.assertEqual([tool.name for tool in grouped.inspect], ["things_validate", "things_get"])
        self.assertEqual(
            [tool.name for tool in grouped.runtime],
            [
                "wot_get_runtime_health",
                "wot_read_property",
                "things_upsert",
                "wot_invoke_action",
                "wot_write_property",
                "wot_subscribe_event",
                "wot_remove_subscription",
            ],
        )
        self.assertEqual(
            [tool.name for tool in grouped.runtime_read],
            ["wot_get_runtime_health", "wot_read_property"],
        )
        self.assertEqual(
            [tool.name for tool in grouped.virtual_authoring_runtime],
            [
                "wot_get_runtime_health",
                "wot_read_property",
                "wot_invoke_action",
                "wot_subscribe_event",
                "wot_remove_subscription",
            ],
        )
        self.assertEqual(
            [tool.name for tool in grouped.discovery_and_inspect],
            [
                "registry_health",
                "things_search",
                "things_sparql",
                "things_validate",
                "things_get",
            ],
        )

    def test_discovery_branch_sends_no_tool_to_the_model_twice(self) -> None:
        # The discovery branch is built from discovery + discovery_authoring + runtime.
        # A name listed in two of those groups reaches bind_tools twice, which some
        # providers reject outright as a duplicate function name.
        grouped = partition_registry_tools(
            [
                _tool("registry_health"),
                _tool("things_search"),
                _tool("things_get"),
                _tool("things_validate"),
                _tool("things_upsert"),
                _tool("things_delete"),
                _tool("wot_read_property"),
                _tool("wot_invoke_action"),
            ]
        )

        names = [
            tool.name for tool in grouped.discovery + grouped.discovery_authoring + grouped.runtime
        ]

        self.assertCountEqual(names, set(names))

    def test_group_local_tools_requires_expected_tools(self) -> None:
        grouped = group_local_tools(
            [
                _tool("run_code"),
                _tool("get_current_time"),
                _tool("discover_external"),
                _tool("onboard_candidate"),
                _tool("create_virtual_thing"),
                _tool("add_virtual_property"),
                _tool("add_virtual_action"),
                _tool("add_virtual_event"),
                _tool("activate_virtual_thing"),
                _tool("delete_virtual_thing"),
                _tool("emit_virtual_thing_event"),
            ]
        )

        self.assertEqual(grouped.run_code.name, "run_code")
        self.assertEqual(grouped.get_current_time.name, "get_current_time")
        self.assertEqual(
            [tool.name for tool in grouped.external_discovery_tools],
            ["discover_external", "onboard_candidate"],
        )
        self.assertEqual(
            [tool.name for tool in grouped.virtual_thing_tools],
            [
                "create_virtual_thing",
                "add_virtual_property",
                "add_virtual_action",
                "add_virtual_event",
                "activate_virtual_thing",
                "delete_virtual_thing",
                "emit_virtual_thing_event",
            ],
        )

    def test_group_local_tools_raises_when_required_tool_is_missing(self) -> None:
        with self.assertRaisesRegex(ValueError, "get_current_time"):
            group_local_tools([_tool("run_code")])


if __name__ == "__main__":
    unittest.main()
