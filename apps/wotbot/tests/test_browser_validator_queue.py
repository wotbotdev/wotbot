"""Requests to the panel validator wait briefly for its only browser."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from wotbot.panels import browser_validator as validator


@pytest.fixture(autouse=True)
def fresh_queue(monkeypatch):
    monkeypatch.setattr(validator, "_slot", asyncio.Semaphore(1))
    monkeypatch.setattr(validator, "_waiting", 0)


async def _use(done, name, *, preview=False):
    async with validator._turn(preview=preview):
        done.append(name)
        await asyncio.sleep(0)


def test_a_panel_waits_for_a_chart_picture_and_keeps_its_place():
    async def scenario():
        done = []
        async with validator._turn(preview=True):
            pictures = [
                asyncio.create_task(_use(done, f"picture {i}", preview=True)) for i in range(2)
            ]
            await asyncio.sleep(0)
            with pytest.raises(HTTPException) as busy:
                await _use(done, "picture 2", preview=True)
            assert busy.value.status_code == 503
            panels = [asyncio.create_task(_use(done, f"panel {i}")) for i in range(2)]
            await asyncio.sleep(0)
            with pytest.raises(HTTPException):  # still bounded
                await _use(done, "panel 2")
            assert done == []
        await asyncio.gather(*pictures, *panels)
        assert done == ["picture 0", "picture 1", "panel 0", "panel 1"]
        assert validator._waiting == 0

    asyncio.run(scenario())


def test_waiting_ends_and_frees_the_place(monkeypatch):
    monkeypatch.setattr(validator, "QUEUE_SECONDS", 0.01)

    async def scenario():
        done = []
        async with validator._turn(preview=False):
            with pytest.raises(HTTPException) as busy:
                await _use(done, "late")
            assert busy.value.status_code == 503
        assert validator._waiting == 0
        await _use(done, "next")
        assert done == ["next"]

    asyncio.run(scenario())
