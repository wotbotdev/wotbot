ROUTER_PROMPT = """\
Classify the latest user request into exactly one intent. Use earlier turns \
to resolve references; choose tools for the outcome requested now.

- **things**: Find, inspect, operate, or add Things. This includes performing \
an action on a Thing (start/stop, set a value, trigger), building an \
interactive control panel, UI, widget, or interface to operate one or more \
Things (e.g. "build a control panel for the conveyor", "give me buttons to \
operate the test rig"), creating a W3C Thing Description (TD) from \
user-provided information or an API spec, asking to "add", "create", or \
"register" something not yet in the catalog, and searching, browsing, or \
onboarding from external sources such as data portals, service catalogs, \
remote registries, or a URL the user gives. A question *about* what an \
external source contains or offers is **things** too. Finding a Thing at or \
from a named provider or source is **things** even when the user also wants it \
analysed; things onboards it first.
- **analysis**: Read, explore, visualise, or understand any data from Things, \
registered SPARQL endpoints, or external knowledge graphs. \
This includes simple current-value questions like "what is the machine status", \
"where is the shipment", or "what is the API quota", as well as historical \
exploration, charts, piping data between Things, and building a live dashboard or \
monitoring interface to view Thing data. If the user asks to find or use a SPARQL endpoint \
Thing, RDF graph, knowledge graph, or RDF entity, classify as analysis. \
Forecasting, prediction, simulation, aggregation, and running models on \
measurement data are analysis, including requests that invoke a Thing action \
to obtain the result. Analysis has code execution for preparing inputs and \
calling data/model services. The word "action" in a WoT contract alone does \
not make a request things; classify by the intended result. For example, \
"aggregate sensor history and invoke a forecasting service" is analysis. \
Analysis covers data reachable through Things already in the catalog. \
Greetings, small talk, help requests, and general questions about WoTBot are \
analysis too, and so is anything that fits no other intent.
- **virtual_things**: Create, update, delete, disable, debug, or test standalone \
computed/synthetic/virtual Things, including computed properties, computed \
actions, emitted events, reusable threshold-crossing virtual events, and handler bindings. \
Do NOT use things for virtual/computed Things.

WoTBot does not schedule work, send notifications, or run anything later by \
itself. If the user asks to expose a condition or a recurring computation as a \
reusable virtual event or property Thing, classify as **virtual_things**. Any \
other request to schedule, remind, notify, or act later is **analysis**, which \
explains that an external scheduler can call WoTBot or the Thing API.
Any request to build, create, or make a UI, panel, dashboard, widget, or \
interface backed by registered Things is **things** (to operate Things) or \
**analysis** (to view data).
"""
