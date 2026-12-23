"""Merging a regenerated Thing Description over one that people edited."""

from __future__ import annotations

import pytest

from wotbot.discovery.errors import RefreshConflictError
from wotbot.discovery.refresh import GENERATED_BY, generated_diff, merge_generated_document

_OWN = {GENERATED_BY: "api"}


def merge(current: dict, generated: dict):
    return merge_generated_document({"id": "urn:a", **current}, generated, marker="api")


def test_manual_additions_survive_and_generated_ones_are_replaced() -> None:
    merged, dropped = merge(
        {
            "title": "Renamed",
            "events": {"alarm": {}},
            "actions": {"mine": {"title": "Mine"}, "old": {**_OWN}},
            "links": [{"href": "https://mine"}, {"href": "https://old", **_OWN}],
        },
        {
            "id": "urn:other",
            "title": "Generated",
            "actions": {"new": {**_OWN}},
            "links": [{"href": "https://new", **_OWN}],
        },
    )
    assert (merged["id"], merged["title"]) == ("urn:a", "Renamed")
    assert merged["events"] == {"alarm": {}}
    assert set(merged["actions"]) == {"mine", "new"}
    assert [link["href"] for link in merged["links"]] == ["https://mine", "https://new"]
    assert dropped == ()


def test_a_credential_is_kept_only_for_an_unchanged_definition() -> None:
    same = {"scheme": "bearer", **_OWN}
    merged, dropped = merge(
        {
            "securityDefinitions": {
                "mine": {"scheme": "basic"},
                "same": same,
                "changed": {"scheme": "bearer", **_OWN},
                "gone": {"scheme": "apikey", **_OWN},
            },
            "security": ["mine", "same", "gone"],
        },
        {
            "securityDefinitions": {"same": same, "changed": {"scheme": "basic", **_OWN}},
            "security": ["same", "changed"],
        },
    )
    assert dropped == ("changed", "gone")
    assert set(merged["securityDefinitions"]) == {"mine", "same", "changed"}
    assert merged["security"] == ["mine", "same", "changed"]


def test_security_may_be_a_single_name() -> None:
    # The TD standard allows a string instead of a list.
    merged, _dropped = merge(
        {"securityDefinitions": {"mine": {"scheme": "basic"}}, "security": "mine"},
        {"securityDefinitions": {"new": {"scheme": "nosec", **_OWN}}, "security": "new"},
    )
    assert merged["security"] == ["mine", "new"]


@pytest.mark.parametrize("kind", ["actions", "securityDefinitions"])
def test_a_manual_name_is_never_overwritten(kind: str) -> None:
    with pytest.raises(RefreshConflictError, match="same"):
        merge({kind: {"same": {"title": "Mine"}}}, {kind: {"same": {**_OWN}}})


def test_the_diff_names_what_changes() -> None:
    before = {
        "actions": {"gone": {**_OWN}, "changed": {**_OWN, "title": "a"}, "mine": {}},
        "wotbot:generation": {"specificationDigest": "1", "serverUrl": "https://a"},
    }
    after = {
        "actions": {"new": {**_OWN}, "changed": {**_OWN, "title": "b"}, "mine": {"title": "x"}},
        "wotbot:generation": {"specificationDigest": "1", "serverUrl": "https://b"},
    }
    assert generated_diff(before, after, marker="api") == {
        "added_actions": ["new"],
        "removed_actions": ["gone"],
        "changed_actions": ["changed"],
        "metadata_changed": False,
        "server_changed": True,
        "security_changed": False,
    }
    unchanged = generated_diff({}, {}, marker="api")
    assert not any(unchanged.values())
