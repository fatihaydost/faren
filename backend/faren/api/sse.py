"""Async bounded EventBus (C7) and GET /api/events typed SSE stream (spec §3.9 v1.2)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from types import TracebackType
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.types import Send

from faren.api.events_models import SSEEvent, make_heartbeat_event

DEFAULT_MAX_QUEUE_SIZE: int = 64

_SSE_RESPONSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


class _Subscriber:
    """Internal per-subscriber state managed by EventBus."""

    __slots__ = ("radar_id", "queue", "closed", "overflowed")

    def __init__(self, *, radar_id: str | None, max_queue_size: int) -> None:
        self.radar_id: str | None = radar_id
        self.queue: asyncio.Queue[SSEEvent | None] = asyncio.Queue(maxsize=max_queue_size)
        self.closed: bool = False
        self.overflowed: bool = False


class EventSubscription(AsyncIterator[SSEEvent]):
    """Active EventBus subscription supporting async iteration, aclose(), and async with."""

    def __init__(self, bus: EventBus, subscriber: _Subscriber) -> None:
        self._bus = bus
        self._subscriber = subscriber

    @property
    def radar_id(self) -> str | None:
        """Optional radar filter bound to this subscription."""
        return self._subscriber.radar_id

    @property
    def overflowed(self) -> bool:
        """Return True iff this subscription was evicted due to queue overflow (C7)."""
        return self._subscriber.overflowed

    @property
    def closed(self) -> bool:
        """Return True iff this subscription is closed."""
        return self._subscriber.closed

    def close(self) -> None:
        """Synchronously unsubscribe and wake any waiter with an end-of-stream sentinel."""
        self._bus._close_subscriber(self._subscriber)

    async def aclose(self) -> None:
        """Close the subscription asynchronously (compatible with contextlib.aclosing)."""
        self.close()

    def __aiter__(self) -> EventSubscription:
        return self

    async def __anext__(self) -> SSEEvent:
        if self._subscriber.closed:
            self._bus._remove_subscriber(self._subscriber)
            raise StopAsyncIteration
        try:
            event = await self._subscriber.queue.get()
        except BaseException:
            self.close()
            raise
        if event is None or self._subscriber.closed:
            self._bus._remove_subscriber(self._subscriber)
            raise StopAsyncIteration
        return event

    async def __aenter__(self) -> EventSubscription:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class EventBus:
    """In-memory bounded pub/sub event bus with C7 slow-consumer eviction.

    When a subscriber's bounded queue overflows on ``publish()``, the subscriber is
    immediately evicted and sent an end-of-stream sentinel rather than silently dropping
    events. Its SSE stream closes so the client reconnects and reconciles state via REST.
    """

    def __init__(self, max_queue_size: int = DEFAULT_MAX_QUEUE_SIZE) -> None:
        if (
            isinstance(max_queue_size, bool)
            or not isinstance(max_queue_size, int)
            or max_queue_size < 1
        ):
            raise ValueError(f"max_queue_size must be a positive integer, got {max_queue_size!r}")
        self._max_queue_size = max_queue_size
        self._subscribers: set[_Subscriber] = set()

    @property
    def max_queue_size(self) -> int:
        """Maximum buffered events allowed per subscriber before C7 eviction."""
        return self._max_queue_size

    @property
    def subscriber_count(self) -> int:
        """Current count of active subscribers."""
        return len(self._subscribers)

    def subscribe(self, radar_id: str | None = None) -> EventSubscription:
        """Register a new subscriber immediately and return its async iterator handle."""
        if radar_id is not None and not radar_id.strip():
            raise ValueError("radar_id must not be empty or whitespace-only")
        subscriber = _Subscriber(radar_id=radar_id, max_queue_size=self._max_queue_size)
        self._subscribers.add(subscriber)
        return EventSubscription(self, subscriber)

    def publish(self, event: SSEEvent) -> int:
        """Publish an event to all matching active subscribers without blocking.

        Returns the number of subscribers whose queues accepted the event. Any matching
        subscriber whose queue is full is evicted immediately (C7) without affecting
        healthy subscribers.

        Thread-safety: must be invoked from the event-loop thread. Callers running on
        other threads must schedule delivery via ``loop.call_soon_threadsafe``.
        """
        delivered = 0
        for subscriber in list(self._subscribers):
            if subscriber.closed:
                self._subscribers.discard(subscriber)
                continue
            if not self._matches(subscriber, event):
                continue
            try:
                subscriber.queue.put_nowait(event)
            except asyncio.QueueFull:
                subscriber.overflowed = True
                self._close_subscriber(subscriber)
            else:
                delivered += 1
        return delivered

    def close_all(self) -> int:
        """Close all active subscribers cleanly and idempotently (used on app shutdown)."""
        subscribers = list(self._subscribers)
        for subscriber in subscribers:
            self._close_subscriber(subscriber)
        return len(subscribers)

    @staticmethod
    def _matches(subscriber: _Subscriber, event: SSEEvent) -> bool:
        if subscriber.radar_id is None:
            return True
        if event.type == "system.heartbeat":
            return True
        return event.radar_id == subscriber.radar_id

    def _remove_subscriber(self, subscriber: _Subscriber) -> None:
        self._subscribers.discard(subscriber)

    def _close_subscriber(self, subscriber: _Subscriber) -> None:
        if subscriber.closed:
            self._subscribers.discard(subscriber)
            return
        subscriber.closed = True
        self._subscribers.discard(subscriber)
        while True:
            try:
                subscriber.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            subscriber.queue.put_nowait(None)
        except asyncio.QueueFull:
            pass


def format_sse_frame(event: SSEEvent) -> str:
    """Serialize an SSEEvent envelope into wire-format Server-Sent Events framing."""
    return f"id: {event.event_id}\nevent: {event.type}\ndata: {event.model_dump_json()}\n\n"


def _consume_closing_task_exception(task: asyncio.Task[SSEEvent]) -> None:
    """Retrieve expected StopAsyncIteration on cancelled/closing tasks to avoid warnings."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None and not isinstance(exc, StopAsyncIteration):
        task.get_loop().call_exception_handler(
            {
                "message": "Unexpected exception in SSE subscription task",
                "exception": exc,
                "task": task,
            }
        )


class _SSEStreamingResponse(StreamingResponse):
    """StreamingResponse that guarantees synchronous cleanup on disconnect or cancel."""

    def __init__(
        self,
        content: AsyncIterator[str],
        *,
        on_close: Callable[[], None],
        headers: Mapping[str, str] | None = None,
        media_type: str | None = None,
    ) -> None:
        super().__init__(content=content, headers=headers, media_type=media_type)
        self._on_close = on_close

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            self._on_close()


def create_sse_router() -> APIRouter:
    """Create the FastAPI router exposing the typed GET /api/events SSE stream."""
    router = APIRouter()

    @router.get(
        "/api/events",
        tags=["events"],
        response_class=StreamingResponse,
        responses={
            200: {
                "description": "Typed Server-Sent Events stream (spec §3.9 v1.2).",
                "content": {
                    "text/event-stream": {
                        "schema": {"$ref": "#/components/schemas/SSEEvent"},
                    }
                },
            }
        },
    )
    async def stream_events(
        request: Request,
        radar_id: Annotated[
            str | None,
            Query(
                min_length=1,
                description="Optional radar ID filter; system.heartbeat events are always sent.",
            ),
        ] = None,
        last_event_id: Annotated[
            str | None,
            Header(
                alias="Last-Event-ID",
                convert_underscores=False,
                description=(
                    "Accepted per SSE spec; M0 is live-only and does not replay prior events."
                ),
            ),
        ] = None,
    ) -> StreamingResponse:
        # M0 accepts Last-Event-ID without error and streams live events only (spec §3.9 v1.2).
        _ = last_event_id
        if radar_id is not None and not radar_id.strip():
            raise HTTPException(
                status_code=422,
                detail="radar_id must not be empty or whitespace-only",
            )

        def is_shutting_down() -> bool:
            if getattr(request.app.state, "shutting_down", False):
                return True
            server = getattr(request.app.state, "server", None)
            return bool(getattr(server, "should_exit", False))

        if is_shutting_down():

            async def empty_stream() -> AsyncIterator[str]:
                if False:
                    yield ""

            return _SSEStreamingResponse(
                empty_stream(),
                on_close=lambda: None,
                media_type="text/event-stream",
                headers=_SSE_RESPONSE_HEADERS,
            )

        event_bus: EventBus = request.app.state.event_bus
        heartbeat_interval_s: float = request.app.state.heartbeat_interval_s
        subscription = event_bus.subscribe(radar_id=radar_id)
        next_event_task: asyncio.Task[SSEEvent] | None = None

        def cleanup() -> None:
            nonlocal next_event_task
            task = next_event_task
            next_event_task = None
            if task is not None:
                if not task.done():
                    task.cancel()
                    task.add_done_callback(_consume_closing_task_exception)
                else:
                    _consume_closing_task_exception(task)
            subscription.close()

        async def event_stream() -> AsyncIterator[str]:
            nonlocal next_event_task
            seq = 0
            try:
                if await request.is_disconnected() or subscription.closed or is_shutting_down():
                    return
                seq += 1
                yield format_sse_frame(make_heartbeat_event(seq))

                while True:
                    if await request.is_disconnected() or subscription.closed or is_shutting_down():
                        break
                    if next_event_task is None:
                        next_event_task = asyncio.create_task(anext(subscription))

                    done, _ = await asyncio.wait(
                        {next_event_task},
                        timeout=heartbeat_interval_s,
                    )
                    if done:
                        task = next_event_task
                        next_event_task = None
                        try:
                            event = task.result()
                        except StopAsyncIteration:
                            break
                        yield format_sse_frame(event)
                    else:
                        if (
                            await request.is_disconnected()
                            or subscription.closed
                            or is_shutting_down()
                        ):
                            break
                        seq += 1
                        yield format_sse_frame(make_heartbeat_event(seq))
            finally:
                cleanup()

        return _SSEStreamingResponse(
            event_stream(),
            on_close=cleanup,
            media_type="text/event-stream",
            headers=_SSE_RESPONSE_HEADERS,
        )

    return router


__all__ = [
    "DEFAULT_MAX_QUEUE_SIZE",
    "EventBus",
    "EventSubscription",
    "create_sse_router",
    "format_sse_frame",
]
