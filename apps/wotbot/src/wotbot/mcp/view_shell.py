"""The MCP Apps view of agent results: one fixed ``ui://`` page for every result.

Hosts that support MCP Apps render this page next to a tool call and hand it
the tool's result. It shows the charts and pictures of that result by their view
links, each in a frame of WoTBot's own origin. The views load their scripts and
map tiles under WoTBot's policy, so the only thing the host must allow is framing
WoTBot (``frameDomains``). Panels reach devices with the sign-in of whoever looks
at them, which a frame inside another site does not have. They get a button that
opens them in WoTBot.

The page speaks the MCP Apps protocol (2026-01-26) directly; it needs no
library. Hosts without MCP Apps ignore it and show the result's text and
pictures instead.
"""

from __future__ import annotations

import json

EXTENSION_ID = "io.modelcontextprotocol/ui"
APP_MIME_TYPE = "text/html;profile=mcp-app"
VIEW_URI = "ui://wotbot/view"
# The tools whose results can carry views.
VIEW_TOOLS = frozenset({"ask_wotbot", "task_get", "task_resume", "artifact_get", "panel_get"})

_SCRIPT = r"""
const ORIGIN = __ORIGIN__;
const root = document.getElementById("views");
let nextId = 1;
const waiting = new Map();

function send(message) {
  window.parent.postMessage({ jsonrpc: "2.0", ...message }, "*");
}
function request(method, params) {
  const id = nextId++;
  send({ id, method, params });
  return new Promise((resolve) => waiting.set(id, resolve));
}
function resize() {
  send({
    method: "ui/notifications/size-changed",
    params: { height: Math.ceil(document.documentElement.getBoundingClientRect().height) },
  });
}

// Every view of a result: a task's artifacts, or one artifact.
function viewsOf(result) {
  const data = (result && result.structuredContent) || {};
  const found = [];
  const add = (item) => {
    const panel = !!item && typeof item.panelUrl === "string";
    const link = panel ? item.panelUrl : item && item.viewUrl;
    if (typeof link !== "string") return;
    let url;
    try { url = new URL(link); } catch { return; }
    if (url.origin !== ORIGIN) return;
    if (panel ? url.pathname !== "/panels" : !url.pathname.startsWith("/v/")) return;
    if (!found.some((view) => view.url === url.href)) {
      const name = item.name || item.title || (panel ? "Panel" : "View");
      found.push({ url: url.href, name, panel, kind: item.mimeType || "" });
    }
  };
  add(data);
  (Array.isArray(data.artifacts) ? data.artifacts : []).forEach(add);
  return found;
}

function heightFor(view) {
  return view.kind.startsWith("image/") ? 520 : 480;
}

function show(views) {
  root.replaceChildren();
  if (!views.length) { resize(); return; }
  const bar = document.createElement("div");
  bar.className = "bar";
  const frame = document.createElement("iframe");
  frame.title = "WoTBot view";
  frame.allow = "camera; microphone; xr-spatial-tracking; fullscreen";
  const note = document.createElement("p");
  note.textContent = "Panels open in WoTBot, where you sign in.";
  const open = document.createElement("button");
  open.className = "open";
  let current = views[0];
  const select = (view, tab) => {
    current = view;
    frame.hidden = view.panel;
    note.hidden = !view.panel;
    frame.src = view.panel ? "about:blank" : view.url;
    frame.style.height = heightFor(view) + "px";
    open.textContent = view.panel ? "Open " + view.name + " in WoTBot" : "Open in new tab";
    bar.querySelectorAll(".tab").forEach((other) => other.classList.toggle("on", other === tab));
    resize();
  };
  views.forEach((view, index) => {
    const tab = document.createElement("button");
    tab.className = "tab";
    tab.textContent = view.name;
    tab.onclick = () => select(view, tab);
    if (views.length > 1) bar.append(tab);
    if (index === 0) queueMicrotask(() => select(view, tab));
  });
  open.onclick = () => request("ui/open-link", { url: current.url });
  bar.append(open);
  root.append(bar, note, frame);
}

window.addEventListener("message", (event) => {
  if (event.source !== window.parent) return;
  const message = event.data;
  if (!message || message.jsonrpc !== "2.0") return;
  if (message.method === undefined && waiting.has(message.id)) {
    waiting.get(message.id)(message.result);
    waiting.delete(message.id);
  } else if (message.method === "ui/notifications/tool-result") {
    show(viewsOf(message.params));
  } else if (message.method !== undefined && message.id !== undefined) {
    send({ id: message.id, result: {} });
  }
});

request("ui/initialize", {
  appInfo: { name: "WoTBot views", version: "1.0.0" },
  appCapabilities: {},
  protocolVersion: "2026-01-26",
}).then(() => {
  send({ method: "ui/notifications/initialized", params: {} });
  resize();
});
"""

_STYLE = """
html, body { margin: 0; font: 13px system-ui, sans-serif; background: transparent; }
.bar { display: flex; gap: 4px; align-items: center; padding: 0 0 6px; flex-wrap: wrap; }
.bar button { font: inherit; border: 1px solid #d0d5dd; background: #fff; border-radius: 6px;
  padding: 3px 10px; cursor: pointer; color: #344054; }
.bar .tab.on { background: #eef2f6; border-color: #98a2b3; }
.bar .open { margin-left: auto; }
[hidden] { display: none !important; }
p { margin: 0; color: #475467; }
iframe { display: block; width: 100%; border: 0; border-radius: 8px; background: #fff; }
"""


def view_shell(ui_origin: str) -> str:
    origin = json.dumps(ui_origin.rstrip("/"))
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>WoTBot</title><style>{_STYLE}</style></head>"
        "<body><div id='views'></div>"
        f"<script>{_SCRIPT.replace('__ORIGIN__', origin)}</script></body></html>"
    )


def view_resource_meta(ui_origin: str) -> dict:
    return {"ui": {"csp": {"frameDomains": [ui_origin.rstrip("/")]}, "prefersBorder": False}}
