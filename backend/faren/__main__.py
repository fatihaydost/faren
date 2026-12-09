"""CLI entrypoint for running Faren's localhost-only FastAPI server."""

from __future__ import annotations

import argparse
import asyncio
import math
import socket
from collections.abc import Sequence
from pathlib import Path
from types import FrameType
from typing import Any

import uvicorn

from faren.api.app import create_app
from faren.api.security import ALLOWED_LOOPBACK_HOSTS
from faren.api.sse import EventBus

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8000
DEFAULT_HEARTBEAT_INTERVAL_S: float = 5.0
DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S: int = 2


class _FarenUvicornServer(uvicorn.Server):
    """Uvicorn server subclass that closes active SSE streams promptly on exit signals."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self._loop: asyncio.AbstractEventLoop | None = None

    def _get_app_state(self) -> Any | None:
        return getattr(self.config.app, "state", None)

    def _close_event_streams(self) -> None:
        state = self._get_app_state()
        if state is None:
            return
        state.shutting_down = True
        event_bus: EventBus | None = getattr(state, "event_bus", None)
        if event_bus is not None:
            event_bus.close_all()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        state = self._get_app_state()
        if state is not None:
            state.shutting_down = False
            state.server = self
        await super().startup(sockets=sockets)

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        state = self._get_app_state()
        if state is not None:
            state.shutting_down = True
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._close_event_streams)
            except RuntimeError:
                pass
        else:
            self._close_event_streams()

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._close_event_streams()
        try:
            await super().shutdown(sockets=sockets)
        finally:
            state = self._get_app_state()
            if state is not None and getattr(state, "server", None) is self:
                state.server = None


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
        bind_port=args.port,
    )
    config = uvicorn.Config(
        app,
        host=args.host,
        port=args.port,
        timeout_graceful_shutdown=DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    )
    server = _FarenUvicornServer(config)
    server.run()


__all__ = [
    "DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S",
    "DEFAULT_HEARTBEAT_INTERVAL_S",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "_FarenUvicornServer",
    "build_parser",
    "main",
    "parse_args",
    "validate_bind_host",
]


if __name__ == "__main__":
    main()
