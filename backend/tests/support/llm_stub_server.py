"""Offline local HTTP fault-injection OpenAI-compatible stub server on starlette + uvicorn."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Literal, Self

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

_STARTUP_TIMEOUT_S: float = 5.0
_SHUTDOWN_TIMEOUT_S: float = 5.0


@dataclass(frozen=True, slots=True)
class RecordedStubRequest:
    """Exact HTTP request metadata and parsed JSON body captured by ``FaultInjectionLLMStub``."""

    method: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any]
    raw_body: bytes


@dataclass(frozen=True, slots=True)
class StubResponse:
    """Scripted HTTP response returned by ``FaultInjectionLLMStub``."""

    status_code: int = 200
    json_body: dict[str, Any] | None = None
    text_body: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    delay_s: float = 0.0


StubResponseFactory = Callable[[RecordedStubRequest], StubResponse]
StubQueueItem = StubResponse | StubResponseFactory


class _NoSignalUvicornServer(uvicorn.Server):
    """Uvicorn server subclass that skips process-wide signal handler registration."""

    def install_signal_handlers(self) -> None:
        return None


def _bind_ephemeral_loopback_socket() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        actual_port = int(sock.getsockname()[1])
    except Exception:
        sock.close()
        raise
    return sock, actual_port


class FaultInjectionLLMStub:
    """Real local ``127.0.0.1:<ephemeral>`` ``/v1/chat/completions`` fault-injection server."""

    def __init__(self) -> None:
        self._queue: deque[StubQueueItem] = deque()
        self._requests: list[RecordedStubRequest] = []
        self._sock: socket.socket | None = None
        self._server: _NoSignalUvicornServer | None = None
        self._serve_task: asyncio.Task[None] | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._port: int | None = None

    @property
    def host(self) -> str:
        """Return the loopback host bound by this stub server."""
        return "127.0.0.1"

    @property
    def port(self) -> int:
        """Return the ephemeral TCP port bound by this stub server."""
        if self._port is None:
            raise RuntimeError("FaultInjectionLLMStub has not been started")
        return self._port

    @property
    def base_url(self) -> str:
        """Return the OpenAI-compatible ``/v1`` base URL for ``AsyncOpenAI``."""
        return f"http://{self.host}:{self.port}/v1"

    @property
    def requests(self) -> list[RecordedStubRequest]:
        """Return a snapshot list of all captured HTTP requests in arrival order."""
        return list(self._requests)

    @property
    def request_count(self) -> int:
        """Return total HTTP requests received so far."""
        return len(self._requests)

    def reset(self) -> None:
        """Clear queued scripted responses and recorded request history."""
        self._queue.clear()
        self._requests.clear()

    def enqueue(self, item: StubQueueItem) -> None:
        """Append a scripted ``StubResponse`` or callable factory to the FIFO queue."""
        self._queue.append(item)

    def enqueue_completion(
        self,
        content: str,
        *,
        finish_reason: str | None = "stop",
        stop_reason: str | None = None,
        top_level_stop_reason: str | None = None,
        prompt_tokens: int = 10,
        completion_tokens: int = 10,
        total_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        model: str = "stub-model",
        delay_s: float = 0.0,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Queue an HTTP 200 OpenAI chat completion JSON response."""
        resolved_total = (
            total_tokens if total_tokens is not None else prompt_tokens + completion_tokens
        )
        choice: dict[str, Any] = {
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "finish_reason": finish_reason,
        }
        if stop_reason is not None:
            choice["stop_reason"] = stop_reason

        usage: dict[str, Any] = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": resolved_total,
        }
        if reasoning_tokens is not None:
            usage["completion_tokens_details"] = {"reasoning_tokens": reasoning_tokens}

        payload: dict[str, Any] = {
            "id": f"chatcmpl-stub-{len(self._queue) + 1}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [choice],
            "usage": usage,
        }
        if top_level_stop_reason is not None:
            payload["stop_reason"] = top_level_stop_reason

        self.enqueue(
            StubResponse(
                status_code=200,
                json_body=payload,
                headers=dict(headers) if headers else {},
                delay_s=delay_s,
            )
        )

    def enqueue_200_error(
        self,
        message: str = "Upstream provider error",
        *,
        code: int | str = 502,
        delay_s: float = 0.0,
    ) -> None:
        """Queue a gateway HTTP 200 payload containing a top-level ``error`` object."""
        self.enqueue(
            StubResponse(
                status_code=200,
                json_body={"error": {"message": message, "code": code}},
                delay_s=delay_s,
            )
        )

    def enqueue_empty_choices(
        self,
        *,
        model: str = "stub-model",
        delay_s: float = 0.0,
    ) -> None:
        """Queue an HTTP 200 payload with ``choices: []``."""
        self.enqueue(
            StubResponse(
                status_code=200,
                json_body={
                    "id": f"chatcmpl-empty-{len(self._queue) + 1}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 0, "total_tokens": 5},
                },
                delay_s=delay_s,
            )
        )

    def enqueue_truncated(
        self,
        content: str = '{"partial":',
        *,
        via: Literal["finish_reason", "choice_stop_reason", "top_stop_reason"] = "finish_reason",
        prompt_tokens: int = 50,
        completion_tokens: int = 4096,
        reasoning_tokens: int | None = None,
        delay_s: float = 0.0,
    ) -> None:
        """Queue an HTTP 200 truncated completion via ``finish_reason`` or ``stop_reason``."""
        if via == "finish_reason":
            self.enqueue_completion(
                content,
                finish_reason="length",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                reasoning_tokens=reasoning_tokens,
                delay_s=delay_s,
            )
        elif via == "choice_stop_reason":
            self.enqueue_completion(
                content,
                finish_reason=None,
                stop_reason="max_tokens",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                reasoning_tokens=reasoning_tokens,
                delay_s=delay_s,
            )
        else:
            self.enqueue_completion(
                content,
                finish_reason=None,
                top_level_stop_reason="max_tokens",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                reasoning_tokens=reasoning_tokens,
                delay_s=delay_s,
            )

    def enqueue_status(
        self,
        status_code: int,
        *,
        body: dict[str, Any] | str | None = None,
        headers: Mapping[str, str] | None = None,
        retry_after: str | None = None,
        delay_s: float = 0.0,
    ) -> None:
        """Queue a non-2xx HTTP status response (e.g. 429, 500, 503, 401, 402, 404)."""
        merged_headers: dict[str, str] = dict(headers) if headers else {}
        if retry_after is not None:
            merged_headers["Retry-After"] = retry_after

        if isinstance(body, str):
            self.enqueue(
                StubResponse(
                    status_code=status_code,
                    text_body=body,
                    headers=merged_headers,
                    delay_s=delay_s,
                )
            )
        else:
            payload = (
                dict(body)
                if body is not None
                else {"error": {"message": f"Stub HTTP {status_code}"}}
            )
            self.enqueue(
                StubResponse(
                    status_code=status_code,
                    json_body=payload,
                    headers=merged_headers,
                    delay_s=delay_s,
                )
            )

    def enqueue_echo_auth_error(
        self,
        status_code: int = 401,
        *,
        delay_s: float = 0.0,
    ) -> None:
        """Queue an error response that echoes the incoming ``Authorization`` header back."""

        def _factory(req: RecordedStubRequest) -> StubResponse:
            auth_header = req.headers.get("authorization", "")
            return StubResponse(
                status_code=status_code,
                json_body={
                    "error": {
                        "message": f"Rejected credential header: {auth_header}",
                        "code": status_code,
                    }
                },
                delay_s=delay_s,
            )

        self.enqueue(_factory)

    def _build_app(self) -> Starlette:
        async def chat_completions(request: Request) -> Response:
            raw_body = await request.body()
            try:
                parsed_body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed_body = {}
            if not isinstance(parsed_body, dict):
                parsed_body = {"_raw": parsed_body}

            recorded = RecordedStubRequest(
                method=request.method,
                path=request.url.path,
                headers={k.lower(): v for k, v in request.headers.items()},
                body=parsed_body,
                raw_body=raw_body,
            )
            self._requests.append(recorded)

            if not self._queue:
                return JSONResponse(
                    {"error": {"message": "FaultInjectionLLMStub response queue exhausted"}},
                    status_code=500,
                )

            item = self._queue.popleft()
            spec = item(recorded) if callable(item) else item

            if spec.delay_s > 0.0:
                if self._shutdown_event is not None:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self._shutdown_event.wait(), timeout=spec.delay_s)
                else:
                    await asyncio.sleep(spec.delay_s)

            if spec.text_body is not None:
                return PlainTextResponse(
                    spec.text_body,
                    status_code=spec.status_code,
                    headers=spec.headers,
                )
            return JSONResponse(
                spec.json_body if spec.json_body is not None else {},
                status_code=spec.status_code,
                headers=spec.headers,
            )

        return Starlette(
            routes=[
                Route("/v1/chat/completions", chat_completions, methods=["POST"]),
            ]
        )

    async def start(self) -> Self:
        """Bind an ephemeral loopback socket and start the local uvicorn stub server."""
        if self._serve_task is not None:
            return self

        sock, actual_port = _bind_ephemeral_loopback_socket()
        shutdown_event = asyncio.Event()
        self._sock = sock
        self._port = actual_port
        self._shutdown_event = shutdown_event

        app = self._build_app()
        config = uvicorn.Config(
            app=app,
            host="127.0.0.1",
            port=actual_port,
            log_level="error",
            access_log=False,
            lifespan="off",
            timeout_graceful_shutdown=1,
        )
        server = _NoSignalUvicornServer(config)
        serve_task = asyncio.create_task(server.serve(sockets=[sock]))
        self._server = server
        self._serve_task = serve_task

        try:
            deadline = asyncio.get_running_loop().time() + _STARTUP_TIMEOUT_S
            while not server.started:
                if serve_task.done():
                    serve_task.result()
                    raise RuntimeError("FaultInjectionLLMStub uvicorn server exited before startup")
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError(
                        f"Timed out waiting for FaultInjectionLLMStub on {self.base_url} to start"
                    )
                await asyncio.sleep(0.01)
        except Exception:
            await self.stop()
            raise

        return self

    async def stop(self) -> None:
        """Stop the local uvicorn stub server and release its loopback socket cleanly."""
        if self._shutdown_event is not None:
            self._shutdown_event.set()
        if self._server is not None:
            self._server.should_exit = True

        try:
            if self._serve_task is not None:
                if not self._serve_task.done():
                    try:
                        await asyncio.wait_for(self._serve_task, timeout=_SHUTDOWN_TIMEOUT_S)
                    except TimeoutError:
                        if self._server is not None:
                            self._server.force_exit = True
                        self._serve_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await self._serve_task
                else:
                    with suppress(Exception):
                        self._serve_task.result()
        finally:
            if self._sock is not None:
                self._sock.close()
            self._sock = None
            self._server = None
            self._serve_task = None
            self._shutdown_event = None
            self._port = None

    async def __aenter__(self) -> Self:
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc, tb)
        await self.stop()


__all__ = [
    "FaultInjectionLLMStub",
    "RecordedStubRequest",
    "StubQueueItem",
    "StubResponse",
    "StubResponseFactory",
]
