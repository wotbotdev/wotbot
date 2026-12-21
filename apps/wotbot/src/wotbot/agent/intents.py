from dataclasses import dataclass
from enum import StrEnum

AGENT_DESCRIPTION = (
    "WoTBot can discover and onboard devices, APIs and datasets, operate registered Things, "
    "analyze data, and create virtual Things and interactive panels. For scheduled or "
    "event-triggered work, use an external scheduler or workflow tool to call WoTBot."
)

OUTPUT_MODES = [
    "text/plain",
    "application/json",
    "image/png",
    "image/jpeg",
    "application/vnd.plotly.v1+json",
    "application/octet-stream",
]
_SKILLS = [
    (
        "things",
        "Things",
        "Find and inspect registered Things, write values and invoke actions on them, and create interactive control panels. Search registered external catalogs for APIs or datasets, onboard selected results as Things, describe new Things, and request registration of new sources.",
        "Find a traffic dataset in a registered external catalog and add it as a Thing.",
    ),
    (
        "analysis",
        "Analysis",
        "Retrieve and analyze data from registered Things and onboarded datasets. Run Python calculations and produce charts, downloadable files or interactive dashboards. Also answers general questions about WoTBot.",
        "Analyze yesterday's energy use and create a dashboard.",
    ),
    (
        "virtual_things",
        "Virtual Things",
        "Create and manage virtual Things with computed properties, Python actions and emitted events. Combine existing Thing capabilities and shared state into a reusable interface.",
        "Create a virtual Thing that sums the power readings from three meters.",
    ),
]


@dataclass(frozen=True)
class Intent:
    id: str
    name: str
    description: str
    example: str
    entry: str
    outputs: tuple[str, ...]


INTENTS = {
    id: Intent(
        id,
        name,
        description,
        example,
        id + "_llm",
        tuple(OUTPUT_MODES if id == "analysis" else ["text/plain", "application/json"]),
    )
    for id, name, description, example in _SKILLS
}
IntentId = StrEnum("IntentId", {name: name for name in INTENTS})
SKILLS = _SKILLS
