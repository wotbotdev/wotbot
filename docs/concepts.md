# Concepts

This stack is built on the [W3C Web of Things](https://www.w3.org/WoT/) standard,
and its vocabulary is used throughout the code without further explanation.

**From the standard:**

| Term | Meaning |
| --- | --- |
| **Thing** | Any addressable device or service — a lamp, a weather API, a dataset. |
| **Thing Description** (TD) | The JSON-LD document describing one Thing: its metadata, what it can do, and the concrete network calls to do it. The central data structure of this codebase. |
| **Affordance** | One capability declared by a TD. Three kinds: a **property** (readable/writable state), an **action** (an invocable operation), and an **event** (a subscribable stream). |
| **Form** | The transport details inside an affordance — URL, method, content type. The part that turns an abstract capability into an actual HTTP call. |
| **Servient** | A runtime that *consumes* TDs (calling other Things) and/or *produces* them (exposing its own). `wot-runtime` consumes; `virtual-servient` produces. |
| **node-wot** | The reference JavaScript implementation of the standard. Both Node services are built on it. |

**Specific to WoTBot:**

| Term | Meaning |
| --- | --- |
| **Catalog** | The registry of every TD this deployment knows about, owned by `wotbot` and stored in Postgres. |
| **Virtual Thing** | A Thing WoTBot defines itself rather than discovering — computed properties, custom actions, derived events. Defined in `wotbot`, produced as a real TD by `virtual-servient`, then consumed like any other Thing. |
| **Source** | An external catalog to search for new Things (a data portal, an MCP registry, a dataspace connector). Stored separately from the Thing catalog; a source is *not* a TD. |
| **Onboarding** | Turning one search result from a source into a real Thing in the catalog. The search result is a temporary **candidate** until onboarded. |
| **Panel** | A small web interface the agent generates, saved and served on its own isolated origin. |
| **Intent** | Which branch of the agent graph handles a turn — `things`, `analysis`, or `virtual_things`. A router picks one per turn; general questions go to `analysis`. |

**External protocols referenced in the discovery code:** [A2A](https://a2a-protocol.org/)
and [MCP](https://modelcontextprotocol.io/) are agent-to-agent and agent-to-tool
protocols WoTBot both speaks and exposes. [DCAT](https://www.w3.org/TR/vocab-dcat-3/)
and [uData](https://github.com/opendatateam/udata) are open-data catalog standards.
A [WoT Thing Description Directory](https://www.w3.org/TR/wot-discovery/#exploration-directory-api)
(TDD) is the W3C WoT Discovery service that lists registered TDs. The OGC
[SensorThings API](https://docs.ogc.org/is/18-088/18-088.html) (STA) serves sensor
Things, their Datastreams, and Observations over an OData-style REST API.
[EDC](https://eclipse-edc.github.io/documentation/) is the Eclipse Dataspace
Connector, where access to a dataset is negotiated against an
[ODRL](https://www.w3.org/TR/odrl-model/) policy before any transfer.
