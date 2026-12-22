"""FastAPI application and lifespan management."""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from code_executor.models import Settings
from code_executor.processes import harden_server_process, reap_children
from code_executor.runner import Runner


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    logging.basicConfig(level=settings.log_level)
    # Before any code runs: executed code must not read this process's
    # environment (INTERNAL_API_KEY) or memory.
    harden_server_process()

    runner = Runner(settings)
    await runner.start()
    app.state.settings = settings
    app.state.runner = runner

    async def _reaper():
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(runner.cleanup)
            except OSError:
                logging.getLogger(__name__).exception("Cleanup failed")

    async def _collect_exited_processes():
        # What a run started and left behind becomes a child of this process;
        # without this it would linger as a zombie until the pid limit.
        while True:
            await asyncio.sleep(1)
            reap_children()

    reaper = asyncio.create_task(_reaper())
    collector = asyncio.create_task(_collect_exited_processes())
    try:
        yield
    finally:
        reaper.cancel()
        await asyncio.gather(reaper, return_exceptions=True)
        try:
            await runner.close()
        finally:
            collector.cancel()
            await asyncio.gather(collector, return_exceptions=True)
            reap_children()


app = FastAPI(lifespan=lifespan)

# Import routes so they are registered on the app
from code_executor.api import routes as _routes  # noqa: F401
