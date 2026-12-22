"""Command line entrypoint for wotbot process roles."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence


def _exec(args: Sequence[str]) -> None:
    os.execvp(args[0], list(args))


def _serve(args: argparse.Namespace) -> None:
    command = [
        "uvicorn",
        "wotbot.api.main:app",
        "--host",
        args.host,
        "--port",
        str(args.port),
    ]
    if args.reload:
        command.extend(["--reload", "--reload-dir", "src/wotbot"])
    _exec(command)


def _thing_indexer(_args: argparse.Namespace) -> None:
    from wotbot.workers.thing_indexer import run

    run()


def _rdf_service(args: argparse.Namespace) -> None:
    command = [
        "uvicorn",
        "wotbot.rdf.api:app",
        "--host",
        args.host,
        "--port",
        str(args.port),
    ]
    if args.reload:
        command.extend(["--reload", "--reload-dir", "src/wotbot"])
    _exec(command)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="wotbot")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="Run the FastAPI service")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8123)
    serve.add_argument("--reload", action="store_true")
    serve.set_defaults(func=_serve)

    thing_indexer = subparsers.add_parser(
        "thing-indexer",
        help="Run the thing search indexer worker",
    )
    thing_indexer.set_defaults(func=_thing_indexer)

    rdf_service = subparsers.add_parser(
        "rdf-service",
        help="Run the RDF query service",
    )
    rdf_service.add_argument("--host", default="0.0.0.0")
    rdf_service.add_argument("--port", type=int, default=8124)
    rdf_service.add_argument("--reload", action="store_true")
    rdf_service.set_defaults(func=_rdf_service)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
