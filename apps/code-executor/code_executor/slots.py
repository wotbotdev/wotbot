"""How many runs work at once, and which ones may take the last places."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class Slots:
    """Places for runs.

    A run may need another one to finish, when it reads a computed virtual Thing.
    So each says how many places have to stay free besides its own. If every run
    leaves as many as there are runs below it, one of them can always go on.
    """

    def __init__(self, count: int) -> None:
        self._count = count
        self._free = count
        self._waiting: list[tuple[int, asyncio.Future[None]]] = []

    @asynccontextmanager
    async def take(
        self, *, leave_free: int, wait_seconds: float
    ) -> AsyncIterator[None]:
        """Hold a place. Raises TimeoutError if none becomes free in time."""
        place: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        waiting = (min(leave_free, self._count - 1), place)
        self._waiting.append(waiting)
        self._hand_out()
        try:
            async with asyncio.timeout(wait_seconds):
                await asyncio.shield(place)
            yield
        finally:
            if place.done():
                self._free += 1
                self._hand_out()
            else:
                self._waiting.remove(waiting)

    def _hand_out(self) -> None:
        for waiting in list(self._waiting):
            leave_free, place = waiting
            if self._free > leave_free:
                self._free -= 1
                self._waiting.remove(waiting)
                place.set_result(None)
