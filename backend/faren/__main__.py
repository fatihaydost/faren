"""CLI entrypoint for running Faren's localhost-only FastAPI server."""

from __future__ import annotations

import argparse
import math
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from faren.api.app import create_app
from faren.api.security import ALLOWED_LOOPBACK_HOSTS

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8000
DEFAULT_HEARTBEAT_INTERVAL_S: float = 5.0


def validate_bind_host(host: str) -> str:
    """Validate that the requested bind address is strictly loopback in v1."""
    normalized = host.lower() if host.isascii() else ""
    if normalized not in ALLOWED_LOOPBACK_HOSTS:
        allowed = ", ".join(sorted(ALLOWED_LOOPBACK_HOSTS))
        raise ValueError(
            f"Refusing non-loopback bind host {host!r}; Faren v1 binds strictly to loopback "
            f"addresses ({allowed})."
        )
    return normalized


def _parse_host_arg(value: str) -> str:
    try:
        return validate_bind_host(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_port_arg(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid port {value!r}; expected integer 1..65535"
        ) from exc
    if not (1 <= port <= 65535):
        raise argparse.ArgumentTypeError(f"Port {port} out of range; expected 1..65535")
    return port


def _parse_heartbeat_arg(value: str) -> float:
    try:
        interval = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid heartbeat interval {value!r}; expected positive number"
        ) from exc
    if not math.isfinite(interval) or interval <= 0.0:
        raise argparse.ArgumentTypeError(
            f"Heartbeat interval must be a positive finite number, got {value!r}"
        )
    return interval


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for ``python -m faren``."""
    parser = argparse.ArgumentParser(
        prog="faren",
        description="Run Faren's localhost-only FastAPI server.",
    )
    parser.add_argument(
        "--host",
        type=_parse_host_arg,
        default=DEFAULT_HOST,
        help=f"Loopback bind host (default: {DEFAULT_HOST}; non-loopback binds are refused).",
    )
    parser.add_argument(
        "--port",
        type=_parse_port_arg,
        default=DEFAULT_PORT,
        help=f"TCP port to listen on (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Optional SQLite DB path (defaults to FAREN_DB_PATH or XDG data directory).",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=_parse_heartbeat_arg,
        default=DEFAULT_HEARTBEAT_INTERVAL_S,
        help=f"SSE heartbeat interval in seconds (default: {DEFAULT_HEARTBEAT_INTERVAL_S}).",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and validate CLI arguments for ``python -m faren``."""
    return build_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    """Parse CLI arguments and launch the local uvicorn server."""
    args = parse_args(argv)
    app = create_app(
        db_path=args.db_path,
        heartbeat_interval_s=args.heartbeat_interval,
    )
    uvicorn.run(app, host=args.host, port=args.port)


__all__ = [
    "DEFAULT_HEARTBEAT_INTERVAL_S",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "build_parser",
    "main",
    "parse_args",
    "validate_bind_host",
]


if __name__ == "__main__":
    main()
