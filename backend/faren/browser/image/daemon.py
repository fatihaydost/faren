"""faren-browser container daemon (ADR-001 Amendment 2, C3/D2).

Baked into the ``faren-browser`` image at ``/opt/faren-browser/daemon.py`` and never imported
by host code. Uses only the Python standard library plus ``playwright.async_api``.

Lifecycle:
1. Reads the per-boot bearer token from ``/run/faren/token`` (never logged or echoed).
2. Starts a loopback-only ``127.0.0.1:<ephemeral>`` TCP -> Unix forwarder to
   ``/run/faren/egress.sock`` (the host SSRF egress proxy) and points Chromium at it.
3. Connects OUT to ``/run/faren/control.sock``, sends a newline-delimited JSON ``hello``
   handshake and then serves ``health`` / ``fetch`` / ``shutdown`` commands one at a time.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import (  # type: ignore[import-not-found]
    Error as PlaywrightError,
)
from playwright.async_api import (
    TimeoutError as PlaywrightTimeoutError,
)
from playwright.async_api import (
    async_playwright,
)

TOKEN_PATH = "/run/faren/token"
EGRESS_SOCK = "/run/faren/egress.sock"
CONTROL_SOCK = "/run/faren/control.sock"
NO_SANDBOX_ENV = "FAREN_BROWSER_NO_SANDBOX"

MAX_COMMAND_BYTES = 1024 * 1024
MAX_REPLY_BYTES = 16 * 1024 * 1024
REPLY_HEADROOM_BYTES = 64 * 1024
MAX_HTML_BYTES = 7 * 1024 * 1024
MAX_TOKEN_BYTES = 512
FORWARD_CHUNK_BYTES = 64 * 1024
CONTROL_CONNECT_ATTEMPTS = 50
CONTROL_CONNECT_DELAY_S = 0.1

DEFAULT_TIMEOUT_MS = 30_000
MIN_TIMEOUT_MS = 1_000
MAX_TIMEOUT_MS = 120_000
MAX_ACTION_TIMEOUT_MS = 60_000
MAX_ACTIONS = 12
MAX_SCROLL_PX = 20_000
DEFAULT_SCROLL_PX = 2_000
NETWORK_IDLE_SETTLE_MS = 2_500
DEFAULT_MAX_XHR_ITEMS = 16
MAX_XHR_ITEMS = 64
DEFAULT_MAX_XHR_ITEM_BYTES = 1024 * 1024
DEFAULT_MAX_XHR_TOTAL_BYTES = 4 * 1024 * 1024

ALLOWED_SCHEMES = frozenset({"http", "https"})
BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font"})
CAPTURED_RESOURCE_TYPES = frozenset({"xhr", "fetch"})
ACTION_KINDS = frozenset({"wait_for", "click", "scroll", "fill"})
_TEXTUAL_CONTENT_MARKERS = ("json", "text/", "javascript", "xml", "csv")


class CommandError(Exception):
    """A fetch/command failure reported to the host as ``{"ok": false, ...}``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FetchRequest:
    request_id: str
    url: str
    actions: list[dict[str, Any]]
    timeout_ms: int
    max_xhr_items: int
    max_xhr_item_bytes: int
    max_xhr_total_bytes: int
    ignore_https_errors: bool


@dataclass
class XhrCapture:
    max_items: int
    max_item_bytes: int
    max_total_bytes: int
    items: list[dict[str, Any]] = field(default_factory=list)
    total_bytes: int = 0
    pending: set[asyncio.Task[None]] = field(default_factory=set)


def _log(message: str) -> None:
    print(f"faren-browser: {message}", file=sys.stderr, flush=True)


def is_http_url(url: Any) -> bool:
    if not isinstance(url, str) or not url or any(ord(ch) <= 0x20 for ch in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in ALLOWED_SCHEMES and bool(parts.hostname)


def _bounded_int(raw: Any, *, default: int, low: int, high: int, name: str) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise CommandError("invalid_request", f"{name} must be an integer")
    return max(low, min(high, raw))


def _parse_actions(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_ACTIONS:
        raise CommandError("invalid_request", f"actions must be a list of <= {MAX_ACTIONS}")
    actions: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or item.get("action") not in ACTION_KINDS:
            raise CommandError("invalid_request", "each action needs a supported 'action' kind")
        kind = item["action"]
        selector = item.get("selector")
        value = item.get("value")
        if selector is not None and (not isinstance(selector, str) or not selector.strip()):
            raise CommandError("invalid_request", "action selector must be a non-empty string")
        if value is not None and not isinstance(value, str):
            raise CommandError("invalid_request", "action value must be a string")
        if kind in {"click", "fill"} and selector is None:
            raise CommandError("invalid_request", f"action {kind!r} requires a selector")
        if kind == "fill" and value is None:
            raise CommandError("invalid_request", "action 'fill' requires a value")
        timeout_ms = _bounded_int(
            item.get("timeout_ms"),
            default=5_000,
            low=1,
            high=MAX_ACTION_TIMEOUT_MS,
            name="action timeout_ms",
        )
        actions.append(
            {"action": kind, "selector": selector, "value": value, "timeout_ms": timeout_ms}
        )
    return actions


def parse_fetch_request(command: dict[str, Any]) -> FetchRequest:
    url = command.get("url")
    if not is_http_url(url):
        raise CommandError("invalid_url", "fetch url must be an absolute http:// or https:// URL")
    ignore_https_errors = command.get("ignore_https_errors", False)
    if not isinstance(ignore_https_errors, bool):
        raise CommandError("invalid_request", "ignore_https_errors must be a boolean")
    total_cap = _bounded_int(
        command.get("max_xhr_total_bytes"),
        default=DEFAULT_MAX_XHR_TOTAL_BYTES,
        low=0,
        high=DEFAULT_MAX_XHR_TOTAL_BYTES,
        name="max_xhr_total_bytes",
    )
    return FetchRequest(
        request_id=str(command["id"]),
        url=str(url),
        actions=_parse_actions(command.get("actions")),
        timeout_ms=_bounded_int(
            command.get("timeout_ms"),
            default=DEFAULT_TIMEOUT_MS,
            low=MIN_TIMEOUT_MS,
            high=MAX_TIMEOUT_MS,
            name="timeout_ms",
        ),
        max_xhr_items=_bounded_int(
            command.get("max_xhr_items"),
            default=DEFAULT_MAX_XHR_ITEMS,
            low=0,
            high=MAX_XHR_ITEMS,
            name="max_xhr_items",
        ),
        max_xhr_item_bytes=_bounded_int(
            command.get("max_xhr_item_bytes"),
            default=DEFAULT_MAX_XHR_ITEM_BYTES,
            low=0,
            high=total_cap,
            name="max_xhr_item_bytes",
        ),
        max_xhr_total_bytes=total_cap,
        ignore_https_errors=ignore_https_errors,
    )


def read_token(path: str = TOKEN_PATH) -> str:
    with open(path, "rb") as handle:
        raw = handle.read(MAX_TOKEN_BYTES + 1)
    if len(raw) > MAX_TOKEN_BYTES:
        raise RuntimeError("control token file is too large")
    token = raw.decode("ascii").strip()
    if not token:
        raise RuntimeError("control token file is empty")
    return token


# --------------------------------------------------------------------------------------------
# Loopback TCP -> Unix egress forwarder
# --------------------------------------------------------------------------------------------


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(FORWARD_CHUNK_BYTES)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(OSError, RuntimeError):
            if writer.can_write_eof():
                writer.write_eof()


async def _forward_client(
    client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.open_unix_connection(EGRESS_SOCK)
    except OSError:
        client_writer.close()
        return
    try:
        await asyncio.gather(
            _pipe(client_reader, upstream_writer),
            _pipe(upstream_reader, client_writer),
        )
    finally:
        for writer in (client_writer, upstream_writer):
            with contextlib.suppress(OSError, RuntimeError):
                writer.close()


async def start_egress_forwarder() -> tuple[asyncio.Server, int]:
    server = await asyncio.start_server(_forward_client, host="127.0.0.1", port=0)
    port = int(server.sockets[0].getsockname()[1])
    return server, port


# --------------------------------------------------------------------------------------------
# Fetch execution (fresh hardened BrowserContext per fetch, D2)
# --------------------------------------------------------------------------------------------


def _is_textual(content_type: str) -> bool:
    lowered = content_type.lower()
    return any(marker in lowered for marker in _TEXTUAL_CONTENT_MARKERS)


async def _capture_response(response: Any, capture: XhrCapture) -> None:
    try:
        request = response.request
        if request.resource_type not in CAPTURED_RESOURCE_TYPES:
            return
        if not is_http_url(response.url):
            return
        headers = await response.all_headers()
        content_type = str(headers.get("content-type", "")).strip()
        if not content_type or not _is_textual(content_type):
            return
        declared = headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > capture.max_item_bytes:
            return
        if len(capture.items) >= capture.max_items:
            return
        body: bytes = await response.body()
        if len(body) > capture.max_item_bytes:
            return
        if len(capture.items) >= capture.max_items:
            return
        if capture.total_bytes + len(body) > capture.max_total_bytes:
            return
        capture.total_bytes += len(body)
        capture.items.append(
            {
                "url": response.url,
                "method": str(request.method).upper(),
                "status_code": int(response.status),
                "content_type": content_type[:256],
                "body_b64": base64.b64encode(body).decode("ascii"),
            }
        )
    except Exception:  # noqa: BLE001 - capture is best-effort and must never break a fetch
        return


async def _route_request(route: Any) -> None:
    request = route.request
    if request.resource_type in BLOCKED_RESOURCE_TYPES:
        await route.abort("blockedbyclient")
        return
    if request.is_navigation_request() and not is_http_url(request.url):
        await route.abort("blockedbyclient")
        return
    await route.continue_()


def _remaining_ms(deadline: float) -> int:
    return max(0, int((deadline - time.monotonic()) * 1000))


async def _settle(page: Any, deadline: float) -> None:
    budget = min(NETWORK_IDLE_SETTLE_MS, _remaining_ms(deadline))
    if budget <= 0:
        return
    with contextlib.suppress(PlaywrightTimeoutError, PlaywrightError):
        await page.wait_for_load_state("networkidle", timeout=budget)


async def _run_action(page: Any, action: dict[str, Any], deadline: float) -> None:
    timeout = min(int(action["timeout_ms"]), _remaining_ms(deadline))
    if timeout <= 0:
        raise CommandError("timeout", "fetch deadline exceeded before action")
    kind = action["action"]
    selector = action["selector"]
    if kind == "wait_for":
        if selector is not None:
            await page.wait_for_selector(selector, timeout=timeout)
        else:
            await page.wait_for_timeout(min(timeout, 5_000))
    elif kind == "click":
        await page.click(selector, timeout=timeout)
    elif kind == "fill":
        await page.fill(selector, action["value"], timeout=timeout)
    elif kind == "scroll":
        try:
            pixels = int(action["value"]) if action["value"] is not None else DEFAULT_SCROLL_PX
        except ValueError as exc:
            raise CommandError("invalid_request", "scroll value must be an integer") from exc
        await page.mouse.wheel(0, max(-MAX_SCROLL_PX, min(MAX_SCROLL_PX, pixels)))
        await _settle(page, deadline)


async def _fetch_in_context(browser: Any, req: FetchRequest) -> dict[str, Any]:
    deadline = time.monotonic() + req.timeout_ms / 1000.0
    capture = XhrCapture(
        max_items=req.max_xhr_items,
        max_item_bytes=req.max_xhr_item_bytes,
        max_total_bytes=req.max_xhr_total_bytes,
    )
    context = await browser.new_context(
        accept_downloads=False,
        permissions=[],
        service_workers="block",
        ignore_https_errors=req.ignore_https_errors,
        java_script_enabled=True,
    )
    try:
        await context.route("**/*", _route_request)
        page = await context.new_page()

        def _on_response(response: Any) -> None:
            task = asyncio.ensure_future(_capture_response(response, capture))
            capture.pending.add(task)
            task.add_done_callback(capture.pending.discard)

        if capture.max_items > 0:
            page.on("response", _on_response)

        try:
            response = await page.goto(
                req.url, wait_until="domcontentloaded", timeout=req.timeout_ms
            )
        except PlaywrightTimeoutError as exc:
            raise CommandError(
                "timeout", f"navigation timed out after {req.timeout_ms} ms"
            ) from exc
        except PlaywrightError as exc:
            raise CommandError("navigation_failed", str(exc)[:1024]) from exc
        await _settle(page, deadline)

        for action in req.actions:
            try:
                await _run_action(page, action, deadline)
            except PlaywrightTimeoutError as exc:
                raise CommandError("action_timeout", f"{action['action']} timed out") from exc
            except PlaywrightError as exc:
                raise CommandError("action_failed", str(exc)[:1024]) from exc
        if req.actions:
            await _settle(page, deadline)

        final_url = page.url
        if not is_http_url(final_url):
            raise CommandError("blocked_navigation", "page left the http(s) scheme allowlist")

        html_bytes = (await page.content()).encode("utf-8")
        if len(html_bytes) > MAX_HTML_BYTES:
            raise CommandError(
                "response_too_large", f"rendered HTML exceeds {MAX_HTML_BYTES} bytes"
            )

        if capture.pending:
            await asyncio.wait(
                set(capture.pending), timeout=max(0.1, _remaining_ms(deadline) / 1000)
            )

        status_code = int(response.status) if response is not None else 0
        content_type = ""
        if response is not None:
            headers = await response.all_headers()
            content_type = str(headers.get("content-type", ""))[:256]
        return {
            "url": final_url,
            "status_code": status_code,
            "content_type": content_type,
            "html_b64": base64.b64encode(html_bytes).decode("ascii"),
            "captured_xhr": list(capture.items),
        }
    finally:
        for task in list(capture.pending):
            task.cancel()
        with contextlib.suppress(Exception):
            await context.close()


# --------------------------------------------------------------------------------------------
# Control channel
# --------------------------------------------------------------------------------------------


class Daemon:
    def __init__(self, browser: Any, sandbox_mode: str) -> None:
        self.browser = browser
        self.sandbox_mode = sandbox_mode
        self.pages_served = 0

    async def handle(self, command: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Return ``(reply, should_exit)`` for a single decoded command."""
        request_id = command.get("id")
        if not isinstance(request_id, str) or not request_id:
            return {
                "id": "invalid",
                "ok": False,
                "error_code": "invalid_request",
                "error": "command id must be a non-empty string",
            }, False
        op = command.get("op")
        if op == "health":
            return {
                "id": request_id,
                "ok": True,
                "pages_served": self.pages_served,
                "sandbox_mode": self.sandbox_mode,
            }, False
        if op == "shutdown":
            return {"id": request_id, "ok": True}, True
        if op == "fetch":
            return await self._fetch(request_id, command), False
        return _error(request_id, "invalid_request", f"unsupported op {op!r}"), False

    async def _fetch(self, request_id: str, command: dict[str, Any]) -> dict[str, Any]:
        try:
            req = parse_fetch_request(command)
        except CommandError as exc:
            return _error(request_id, exc.code, exc.message)
        try:
            result = await asyncio.wait_for(
                _fetch_in_context(self.browser, req), timeout=req.timeout_ms / 1000.0 + 5.0
            )
        except CommandError as exc:
            return _error(request_id, exc.code, exc.message)
        except TimeoutError:
            return _error(request_id, "timeout", f"fetch exceeded {req.timeout_ms} ms")
        except Exception as exc:  # noqa: BLE001 - surfaced to the host as a typed error
            return _error(request_id, "internal_error", f"{type(exc).__name__}: {exc}"[:1024])
        finally:
            self.pages_served += 1
        return {"id": request_id, "ok": True, **result, "pages_served": self.pages_served}


def _error(request_id: str, code: str, message: str) -> dict[str, Any]:
    return {"id": request_id, "ok": False, "error_code": code, "error": message[:4096]}


def encode_reply(reply: dict[str, Any]) -> bytes:
    line = json.dumps(reply, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
    if len(line) > MAX_REPLY_BYTES - REPLY_HEADROOM_BYTES:
        fallback = _error(
            str(reply.get("id", "invalid")), "response_too_large", "reply exceeds control frame cap"
        )
        line = json.dumps(fallback, separators=(",", ":")).encode("ascii") + b"\n"
    return line


async def _connect_control() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    last_exc: OSError | None = None
    for _ in range(CONTROL_CONNECT_ATTEMPTS):
        try:
            return await asyncio.open_unix_connection(CONTROL_SOCK, limit=MAX_COMMAND_BYTES)
        except OSError as exc:
            last_exc = exc
            await asyncio.sleep(CONTROL_CONNECT_DELAY_S)
    raise RuntimeError(f"could not connect to control socket: {last_exc}")


async def serve_control(daemon: Daemon, token: str) -> None:
    reader, writer = await _connect_control()
    try:
        hello = {"op": "hello", "token": token, "sandbox_mode": daemon.sandbox_mode}
        writer.write(json.dumps(hello, separators=(",", ":")).encode("ascii") + b"\n")
        await writer.drain()
        while True:
            try:
                line = await reader.readline()
            except (asyncio.LimitOverrunError, ValueError):
                _log("control command exceeded size limit; exiting")
                return
            if not line:
                return
            try:
                command = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                writer.write(encode_reply(_error("invalid", "invalid_request", "invalid JSON")))
                await writer.drain()
                continue
            if not isinstance(command, dict):
                writer.write(encode_reply(_error("invalid", "invalid_request", "not an object")))
                await writer.drain()
                continue
            reply, should_exit = await daemon.handle(command)
            writer.write(encode_reply(reply))
            await writer.drain()
            if should_exit:
                return
    finally:
        with contextlib.suppress(OSError, RuntimeError):
            writer.close()


async def run() -> int:
    token = read_token()
    no_sandbox = os.environ.get(NO_SANDBOX_ENV) == "1"
    sandbox_mode = "no_sandbox_fallback" if no_sandbox else "sandboxed"
    forwarder, bridge_port = await start_egress_forwarder()
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                chromium_sandbox=not no_sandbox,
                args=[
                    "--disable-gpu",
                    "--disable-dev-shm-usage",
                    f"--proxy-server=http://127.0.0.1:{bridge_port}",
                    "--proxy-bypass-list=<-loopback>",
                ],
            )
            try:
                await serve_control(Daemon(browser, sandbox_mode), token)
            finally:
                with contextlib.suppress(Exception):
                    await browser.close()
    finally:
        forwarder.close()
        with contextlib.suppress(Exception):
            await forwarder.wait_closed()
    return 0


def main() -> int:
    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - top-level crash report without secrets
        _log(f"fatal: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
