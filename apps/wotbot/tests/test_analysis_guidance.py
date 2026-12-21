import unittest

from wotbot.agent.prompts import (
    ANALYSIS_PROMPT,
    HANDOFF_PROMPT,
    ROUTER_PROMPT,
    THINGS_PROMPT,
    VIRTUAL_THINGS_PROMPT,
)


class RouterGuidanceTestCase(unittest.TestCase):
    def test_router_prompt_classifies_external_kg_requests_as_analysis(self) -> None:
        self.assertIn("external knowledge graphs", ROUTER_PROMPT)
        self.assertIn("SPARQL endpoint", ROUTER_PROMPT)
        self.assertIn("RDF entity", ROUTER_PROMPT)

    def test_router_prompt_sends_scheduling_to_analysis_and_conditions_to_virtual_things(
        self,
    ) -> None:
        text = " ".join(ROUTER_PROMPT.split())
        self.assertIn("WoTBot does not schedule work", text)
        self.assertIn("reusable virtual event or property Thing", text)
        self.assertIn("act later is **analysis**", text)
        self.assertNotIn("**jobs**", text)

    def test_router_prompt_offers_exactly_the_three_intents(self) -> None:
        for prompt in (ROUTER_PROMPT, HANDOFF_PROMPT):
            with self.subTest(prompt=prompt[:30]):
                for retired in ("**chat**", "**control**", "**discovery**"):
                    self.assertNotIn(retired, prompt)
                for intent in ("**things**", "**analysis**", "**virtual_things**"):
                    self.assertIn(intent, prompt)

    def test_router_prompt_sends_general_questions_and_external_sources(self) -> None:
        text = " ".join(ROUTER_PROMPT.split())
        self.assertIn("general questions about WoTBot are analysis", text)
        self.assertIn("anything that fits no other intent", text)
        self.assertIn("external sources", text)
        self.assertIn("is **things** even when the user also wants it analysed", text)

    def test_analysis_prompt_answers_general_questions_and_points_scheduling_outside(
        self,
    ) -> None:
        text = " ".join(ANALYSIS_PROMPT.split())
        self.assertIn("## General questions", ANALYSIS_PROMPT)
        self.assertIn("Never invent current Thing state", text)
        self.assertIn("WoTBot does not schedule work", text)
        self.assertIn("external scheduler", text)


class AnalysisGuidanceTestCase(unittest.TestCase):
    def test_analysis_prompt_requires_full_affordance_inspection(self) -> None:
        self.assertIn("wot_get_action or wot_get_property", ANALYSIS_PROMPT)
        self.assertIn(
            "Use all relevant services",
            ANALYSIS_PROMPT,
        )
        self.assertIn("get_current_time", ANALYSIS_PROMPT)

    def test_analysis_prompt_keeps_diagnostic_reads_in_the_requested_interval(self) -> None:
        text = " ".join(ANALYSIS_PROMPT.split())
        self.assertIn(
            "Keep every read within that interval, including retries and diagnostics", text
        )
        self.assertIn("Distinguish missing observations from measured zeros", text)
        self.assertIn("Ask before querying neighbouring dates or widening the range", text)

    def test_analysis_prompt_describes_breakdown_workflow(self) -> None:
        self.assertIn("same asset, process, fleet, dataset", ANALYSIS_PROMPT)
        self.assertIn("stacked area chart", ANALYSIS_PROMPT)

    def test_analysis_prompt_describes_typical_workflow(self) -> None:
        self.assertIn("## Typical workflow", ANALYSIS_PROMPT)
        self.assertIn("things_search", ANALYSIS_PROMPT)
        self.assertIn("things_sparql", ANALYSIS_PROMPT)
        self.assertNotIn("query_knowledge", ANALYSIS_PROMPT)
        self.assertNotIn("sparql_query", ANALYSIS_PROMPT)
        self.assertIn("wot_get_action", ANALYSIS_PROMPT)
        self.assertIn("run_code", ANALYSIS_PROMPT)

    def test_analysis_prompt_prefers_direct_reads_for_simple_snapshots(self) -> None:
        self.assertIn("simple current snapshot questions", ANALYSIS_PROMPT)
        self.assertIn("use wot_read_property directly", ANALYSIS_PROMPT)

    def test_analysis_prompt_requires_confirmation_before_writes(self) -> None:
        self.assertIn("treat it as Thing", ANALYSIS_PROMPT)
        self.assertIn("ask for explicit", ANALYSIS_PROMPT)

    def test_analysis_prompt_explains_sparql_tool_choice(self) -> None:
        self.assertIn("## Discovery Tool Choice", ANALYSIS_PROMPT)
        self.assertIn("things_list/things_get", ANALYSIS_PROMPT)
        self.assertIn("things_sparql", ANALYSIS_PROMPT)
        self.assertIn("read-only SPARQL", ANALYSIS_PROMPT)
        self.assertIn("local Thing graph", ANALYSIS_PROMPT)
        self.assertIn("describe_rdf_schema", ANALYSIS_PROMPT)
        self.assertIn("wot.invoke_action", ANALYSIS_PROMPT)
        self.assertIn("sparqlQuery", ANALYSIS_PROMPT)

    def test_active_prompts_do_not_assume_a_home_context(self) -> None:
        combined = f"{ROUTER_PROMPT}\n{THINGS_PROMPT}\n{ANALYSIS_PROMPT}\n{VIRTUAL_THINGS_PROMPT}".casefold()

        for phrase in (
            "household",
            "their home",
            "interface for the home",
            "living room",
            "bedroom",
            "kitchen",
            "thermostat",
            "hvac",
        ):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, combined)

    def test_analysis_prompt_describes_panel_binary_payloads(self) -> None:
        self.assertIn("Binary values", ANALYSIS_PROMPT)
        self.assertIn("wot.binaryToBlob", ANALYSIS_PROMPT)


class ThingsGuidanceTestCase(unittest.TestCase):
    def test_things_prompt_requires_confirmation_for_safety_critical(self) -> None:
        self.assertIn("explicit confirmation", THINGS_PROMPT)
        self.assertIn("safety interlocks", THINGS_PROMPT)
        self.assertIn("heavy equipment", THINGS_PROMPT)

    def test_things_prompt_describes_confirm_then_proceed_flow(self) -> None:
        self.assertIn("until the user confirms", THINGS_PROMPT)

    def test_things_prompt_explains_sparql_tool_choice(self) -> None:
        self.assertIn("things_sparql", THINGS_PROMPT)
        self.assertNotIn("query_knowledge", THINGS_PROMPT)
        self.assertNotIn("sparql_query", THINGS_PROMPT)
        self.assertIn("things_list/things_get", THINGS_PROMPT)
        self.assertIn("read-only SPARQL", THINGS_PROMPT)
        self.assertIn("wot_invoke_action", THINGS_PROMPT)
        self.assertIn("sparqlQuery", THINGS_PROMPT)

    def test_things_prompt_supports_writable_properties(self) -> None:
        self.assertIn("writable properties", THINGS_PROMPT)
        self.assertIn("wot_write_property", THINGS_PROMPT)

    def test_things_prompt_describes_panel_binary_payloads(self) -> None:
        self.assertIn("Binary values", THINGS_PROMPT)
        self.assertIn("wot.binaryFromBytes", THINGS_PROMPT)

    def test_things_prompt_covers_external_sources_and_manual_authoring(self) -> None:
        for phrase in (
            "sources_search",
            "discover_external",
            "onboard_candidate",
            "register_external_source",
            "things_validate",
            "things_upsert",
            "never use a\nsimilar Thing in its place",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, THINGS_PROMPT)


if __name__ == "__main__":
    unittest.main()
