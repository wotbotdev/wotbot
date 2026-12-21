"""FastAPI application and lifespan management."""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from code_executor.models import Settings
from code_executor.processes import harden_server_process, reap_children
from code_executor.session_pool import SessionPool


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    logging.basicConfig(level=settings.log_level)
    # Before any worker starts: executed code must not read this process's
    # environment (INTERNAL_API_KEY) or memory.
    harden_server_process()

    pool = SessionPool(settings)
    app.state.settings = settings
    app.state.pool = pool

    async def _reaper():
        while True:
            await asyncio.sleep(60)
            await pool.cleanup_idle()
            pool.cleanup_old_artifacts()

    async def _collect_exited_workers():
        # Each successful execution retires a worker process; without this
        # they would linger as zombies until the container's pid limit.
        while True:
            await asyncio.sleep(1)
            reap_children()

    reaper = asyncio.create_task(_reaper())
    collector = asyncio.create_task(_collect_exited_workers())
    try:
        yield
    finally:
        reaper.cancel()
        await asyncio.gather(reaper, return_exceptions=True)
        try:
            await pool.shutdown_all()
        finally:
            collector.cancel()
            await asyncio.gather(collector, return_exceptions=True)
            reap_children()


app = FastAPI(lifespan=lifespan)

# Import routes so they are registered on the app
from code_executor.api import routes as _routes  # noqa: E402, F401
