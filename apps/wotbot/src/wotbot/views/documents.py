"""Documents and pictures of chart views.

A chart is shown as a standalone document on a panel host, like a generated
panel, so the figure (model-made data) never runs in the app's own origin. The
same document, screenshotted by the panel validator's browser, becomes the
picture clients without interactive views get.
"""

from __future__ import annotations

import base64
import json
import logging

import httpx

from wotbot.panels.browser_protocol import CLIENT_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

# The same Plotly the code executor's chart documents use.
PLOTLY_SCRIPT = "https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2"
MAX_PREVIEW_BYTES = 1024 * 1024
# What the validator reports when the picture does not show the chart.
_BROKEN = frozenset({"blank", "javascript", "dependency_unavailable", "timeout", "browser"})


def plotly_document(figure: dict, *, title: str = "", static: bool = False) -> str:
    # Inside <script>, "</" could close the element early; JSON allows "<\/".
    data = json.dumps(figure, ensure_ascii=False).replace("</", "<\\/")
    heading = json.dumps(title, ensure_ascii=False).replace("</", "<\\/")
    # The validator waits for this verdict before it takes its picture.
    settled = (
        "window.panelChecksResult = {status: 'passed', checks: [{label: 'chart drawn', "
        "passed: true, error: null}]};"
        if static
        else ""
    )
    config = "{staticPlot: true}" if static else "{responsive: true, displaylogo: false}"
    return (
        "<!DOCTYPE html>"
        '<html><head><meta charset="utf-8"/>'
        f'<script src="{PLOTLY_SCRIPT}"></script>'
        "<style>*{margin:0;padding:0}html,body{width:100%;height:100%;overflow:hidden;"
        "background:#fff}</style>"
        "</head><body>"
        '<div id="plot" style="width:100%;height:100%;"></div>'
        "<script>"
        f"var fig = {data}; document.title = {heading};"
        "var layout = Object.assign({}, fig.layout || {});"
        "delete layout.width; delete layout.height;"
        "layout.autosize = true;"
        f'Plotly.newPlot("plot", fig.data || [], layout, {config})'
        f".then(function () {{ {settled} }});"
        "</script></body></html>"
    )


async def plotly_preview(settings, figure: dict) -> bytes | None:
    """A PNG of the chart, or None when the browser could not draw it."""
    if not settings.panels_enabled:
        # This deployment has no panel validator to draw it.
        return None
    document = plotly_document(figure, static=True)
    # A slow CDN can miss the validator's per-dependency timeout once.
    for _attempt in range(2):
        try:
            # The validator queues the request and gives up at its own deadline.
            async with httpx.AsyncClient(timeout=CLIENT_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    f"{settings.panel_validator_url.rstrip('/')}/validate",
                    params={"preview": "true"},
                    json={"html": document, "capabilities": []},
                )
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError):
            logger.warning("Chart picture unavailable", exc_info=True)
            return None
        problems = {item.get("kind") for item in result.get("diagnostics") or []}
        encoded = result.get("screenshot_base64")
        if not problems & _BROKEN and isinstance(encoded, str):
            try:
                picture = base64.b64decode(encoded)
            except ValueError:
                return None
            return picture if 0 < len(picture) <= MAX_PREVIEW_BYTES else None
        if "dependency_unavailable" not in problems:
            break
    logger.warning("Chart picture not drawn: %s", sorted(problems))
    return None
