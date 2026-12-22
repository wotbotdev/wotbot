"""Chart documents and their pictures."""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest

from wotbot.views import documents
from wotbot.views.documents import plotly_document, plotly_preview

FIGURE = {"data": [{"type": "scatter", "y": [1, 2]}], "layout": {"title": {"text": "</script><b>"}}}


class _Settings:
    panel_validator_url = "http://validator"
    panels_enabled = True


def _validator(monkeypatch, *replies):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        status, body = replies[min(len(calls), len(replies)) - 1]
        return httpx.Response(status, json=body)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        documents.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )
    return calls


def _shot(*kinds):
    return {
        "screenshot_base64": base64.b64encode(b"picture").decode(),
        "diagnostics": [{"kind": kind, "message": ""} for kind in kinds],
    }


def test_the_figure_cannot_end_its_script_element():
    document = plotly_document(FIGURE, title="</script>")
    assert "</script><b>" not in document
    assert document.count("</script>") == 2  # the library and the drawing script


def test_a_drawn_chart_becomes_its_picture(monkeypatch):
    calls = _validator(monkeypatch, (200, _shot()))
    assert asyncio.run(plotly_preview(_Settings, FIGURE)) == b"picture"
    assert "staticPlot" in calls[0]["html"]


@pytest.mark.parametrize("kind", ["blank", "javascript", "timeout"])
def test_a_broken_drawing_has_no_picture(monkeypatch, kind):
    calls = _validator(monkeypatch, (200, _shot(kind)))
    assert asyncio.run(plotly_preview(_Settings, FIGURE)) is None
    assert len(calls) == 1


def test_a_slow_library_download_is_tried_once_more(monkeypatch):
    calls = _validator(monkeypatch, (200, _shot("dependency_unavailable", "blank")), (200, _shot()))
    assert asyncio.run(plotly_preview(_Settings, FIGURE)) == b"picture"
    assert len(calls) == 2


def test_an_unavailable_validator_means_no_picture(monkeypatch):
    _validator(monkeypatch, (503, {"detail": "busy"}))
    assert asyncio.run(plotly_preview(_Settings, FIGURE)) is None


def test_without_the_validator_no_picture_is_requested(monkeypatch):
    class WithoutPanels(_Settings):
        panels_enabled = False

    calls = _validator(monkeypatch, (200, _shot()))
    assert asyncio.run(plotly_preview(WithoutPanels, FIGURE)) is None
    assert calls == []
