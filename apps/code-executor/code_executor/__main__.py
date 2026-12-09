"""Run the executor: ``python -m code_executor [--reload]``."""

from __future__ import annotations

import argparse

import uvicorn

from code_executor.processes import harden_server_process


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m code_executor")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8888)
    parser.add_argument("--reload", action="store_true", help="Restart on code changes")
    args = parser.parse_args()
    # With --reload this process supervises the server and holds the same
    # environment, so it is hardened too; the server hardens itself on start.
    harden_server_process()
    uvicorn.run(
        "code_executor.api.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        reload_dirs=["code_executor"] if args.reload else None,
    )


if __name__ == "__main__":
    main()
