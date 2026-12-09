"""Tests for bounded EventBus (C7) and GET /api/events typed SSE stream."""

from __future__ import annotations

import asyncio
import signal
import socket
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from faren.__main__ import _FarenUvicornServer
from faren.api.app import create_app
from faren.api.events_models import HeartbeatPayload, SSEEvent, is_valid_ulid, new_ulid
from faren.api.sse import EventBus, format_sse_frame


class _NoSignalServer(uvicorn.Server):
    """Uvicorn server subclass that skips signal handler registration inside pytest."""

    def install_signal_handlers(self) -> None:
        return None


@asynccontextmanager
async def _running_server(app: FastAPI) -> AsyncIterator[str]:
    """Serve the FastAPI app on an ephemeral loopback port for real HTTP streaming tests."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])

    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=1,
    )
    server = _NoSignalServer(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        deadline = asyncio.get_running_loop().time() + 5.0
        while not server.started:
            if serve_task.done():
                serve_task.result()
                raise RuntimeError("uvicorn test server exited before starting")
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError("Timed out waiting for uvicorn test server to start")
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(serve_task, timeout=5.0)
        finally:
            sock.close()


async def _read_sse_frames(
    lines_iter: AsyncIterator[str],
    count: int,
    *,
    timeout_s: float = 3.0,
) -> list[dict[str, str]]:
    """Read `count` complete blank-line-delimited SSE frames from an async line iterator."""
    frames: list[dict[str, str]] = []

    async def _collect() -> None:
        current: dict[str, str] = {}
        data_lines: list[str] = []
        async for line in lines_iter:
            if line == "":
                if current or data_lines:
                    if data_lines:
                        current["data"] = "\n".join(data_lines)
                    frames.append(current)
                    current = {}
                    data_lines = []
                    if len(frames) >= count:
                        return
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "data":
                data_lines.append(value)
            else:
                current[field] = value

    await asyncio.wait_for(_collect(), timeout=timeout_s)
    return frames


def _make_domain_event(
    event_type: Any,
    *,
    radar_id: str | None = "rad_1",
    source_id: str | None = "src_1",
    run_id: str | None = "run_1",
    payload: dict[str, Any] | None = None,
) -> SSEEvent:
    """Create a valid non-heartbeat SSEEvent envelope for testing."""
    return SSEEvent(
        v=1,
        event_id=new_ulid(),
        ts=datetime.now(UTC),
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        type=event_type,
        payload=payload if payload is not None else {"step": event_type},
    )


async def test_sse_endpoint_emits_valid_system_heartbeat_envelopes(tmp_path: Path) -> None:
    """GET /api/events streams spec §3.9 typed system.heartbeat frames with ascending ULIDs."""
    app = create_app(db_path=tmp_path / "faren.db", heartbeat_interval_s=0.05)

    async with (
        _running_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url, trust_env=False) as client,
    ):
        async with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["cache-control"] == "no-cache"
            assert response.headers["x-accel-buffering"] == "no"
            assert not any(
                key.lower().startswith("access-control-allow-") for key in response.headers
            )

            lines_iter = response.aiter_lines()
            frames = await _read_sse_frames(lines_iter, count=2, timeout_s=3.0)

    assert len(frames) == 2

    parsed_events: list[SSEEvent] = []
    seqs: list[int] = []
    for frame in frames:
        event = SSEEvent.model_validate_json(frame["data"])
        assert frame["id"] == event.event_id
        assert frame["event"] == "system.heartbeat"
        assert event.v == 1
        assert is_valid_ulid(event.event_id)
        assert event.type == "system.heartbeat"
        assert event.radar_id is None
        assert event.source_id is None
        assert event.run_id is None

        hb = HeartbeatPayload.model_validate(event.payload)
        parsed_events.append(event)
        seqs.append(hb.seq)

    assert seqs == [1, 2]
    assert parsed_events[0].event_id < parsed_events[1].event_id


async def test_sse_endpoint_filters_by_radar_id_and_accepts_last_event_id_live_only(
    tmp_path: Path,
) -> None:
    """?radar_id filters domain events, preserves heartbeats, and treats Last-Event-ID live-only."""
    bus = EventBus()
    app = create_app(
        db_path=tmp_path / "faren.db",
        heartbeat_interval_s=5.0,
        event_bus=bus,
    )

    pre_connect_event = _make_domain_event(
        "run.started",
        radar_id="rad_1",
        payload={"phase": "historical"},
    )
    last_event_id = new_ulid()
    # Publish before any subscriber connects: M0 must NOT buffer or replay pre-connect events.
    assert bus.publish(pre_connect_event) == 0

    async with (
        _running_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url, trust_env=False) as client,
    ):
        async with client.stream(
            "GET",
            "/api/events",
            params={"radar_id": "rad_1"},
            headers={"Last-Event-ID": last_event_id},
        ) as response:
            assert response.status_code == 200
            lines_iter = response.aiter_lines()

            # Initial heartbeat confirms live stream is connected and subscribed.
            initial_frames = await _read_sse_frames(lines_iter, count=1, timeout_s=3.0)
            initial_event = SSEEvent.model_validate_json(initial_frames[0]["data"])
            assert initial_event.type == "system.heartbeat"

            other_radar_event = _make_domain_event(
                "fetch.completed",
                radar_id="rad_2",
                payload={"radar": "rad_2"},
            )
            source_only_event = _make_domain_event(
                "extract.completed",
                radar_id=None,
                source_id="src_unattached",
                payload={"radar": "none"},
            )
            target_event = _make_domain_event(
                "diff.computed",
                radar_id="rad_1",
                payload={"radar": "rad_1", "changes": 2},
            )

            assert bus.publish(other_radar_event) == 0
            assert bus.publish(source_only_event) == 0
            assert bus.publish(target_event) == 1

            next_frames = await _read_sse_frames(lines_iter, count=1, timeout_s=3.0)
            received = SSEEvent.model_validate_json(next_frames[0]["data"])

            assert next_frames[0]["id"] == target_event.event_id
            assert next_frames[0]["event"] == "diff.computed"
            assert received.event_id == target_event.event_id
            assert received.event_id != pre_connect_event.event_id
            assert received.radar_id == "rad_1"
            assert received.payload == {"radar": "rad_1", "changes": 2}


async def test_sse_disconnect_cleans_up_subscriber_with_zero_leak(tmp_path: Path) -> None:
    """Closing the SSE client cleans up the EventBus subscriber with zero leak."""
    app = create_app(db_path=tmp_path / "faren.db", heartbeat_interval_s=5.0)
    bus: EventBus = app.state.event_bus
    assert bus.subscriber_count == 0

    async with (
        _running_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url, trust_env=False) as client,
    ):
        async with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            lines_iter = response.aiter_lines()
            frames = await _read_sse_frames(lines_iter, count=1, timeout_s=3.0)
            assert len(frames) == 1
            assert bus.subscriber_count == 1

        # Wait briefly for TCP FIN / ASGI http.disconnect propagation to uvicorn.
        deadline = asyncio.get_running_loop().time() + 2.0
        while bus.subscriber_count != 0:
            if asyncio.get_running_loop().time() > deadline:
                break
            await asyncio.sleep(0.01)

        assert bus.subscriber_count == 0


async def test_event_bus_closes_slow_subscriber_on_overflow_without_dropping_for_healthy_subscriber() -> (  # noqa: E501
    None
):
    """C7: overflow closes and evicts slow subscriber while healthy subscriber gets all events."""
    bus = EventBus(max_queue_size=2)
    assert bus.max_queue_size == 2

    slow_sub = bus.subscribe()
    healthy_sub = bus.subscribe()
    assert bus.subscriber_count == 2

    healthy_received: list[SSEEvent] = []
    healthy_ready = asyncio.Event()

    async def _consume_healthy() -> None:
        healthy_ready.set()
        async for event in healthy_sub:
            healthy_received.append(event)
            if len(healthy_received) == 3:
                break

    healthy_task = asyncio.create_task(_consume_healthy())
    await healthy_ready.wait()
    await asyncio.sleep(0)

    e1 = _make_domain_event("run.started", payload={"n": 1})
    e2 = _make_domain_event("extract.completed", payload={"n": 2})
    e3 = _make_domain_event("run.finished", payload={"n": 3})

    # Publish 3 events; healthy subscriber drains each one while slow_sub never reads.
    assert bus.publish(e1) == 2
    await asyncio.sleep(0)
    assert bus.publish(e2) == 2
    await asyncio.sleep(0)
    # On the 3rd event, slow_sub's queue (size 2) overflows -> evicted, healthy_sub still gets e3.
    assert bus.publish(e3) == 1

    await asyncio.wait_for(healthy_task, timeout=2.0)

    assert bus.subscriber_count == 1
    assert slow_sub.overflowed is True
    assert slow_sub.closed is True

    # Slow subscriber stream terminates cleanly without silently dropping e1 and continuing.
    slow_received = [event async for event in slow_sub]
    assert slow_received == []

    # Healthy subscriber received all 3 events intact and in order.
    assert [evt.event_id for evt in healthy_received] == [e1.event_id, e2.event_id, e3.event_id]

    await healthy_sub.aclose()
    assert bus.subscriber_count == 0


async def test_sse_http_stream_closes_cleanly_when_bus_evicts_slow_subscriber(
    tmp_path: Path,
) -> None:
    """When EventBus evicts an overflowing subscriber, GET /api/events terminates with EOF."""
    bus = EventBus(max_queue_size=2)
    app = create_app(
        db_path=tmp_path / "faren.db",
        heartbeat_interval_s=5.0,
        event_bus=bus,
    )

    async with (
        _running_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url, trust_env=False) as client,
    ):
        async with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            lines_iter = response.aiter_lines()
            first = await _read_sse_frames(lines_iter, count=1, timeout_s=3.0)
            assert SSEEvent.model_validate_json(first[0]["data"]).type == "system.heartbeat"
            assert bus.subscriber_count == 1

            # Publish 3 events synchronously in one event-loop turn to overflow max_queue_size=2.
            e1 = _make_domain_event("run.started", payload={"n": 1})
            e2 = _make_domain_event("diff.computed", payload={"n": 2})
            e3 = _make_domain_event("run.finished", payload={"n": 3})
            assert bus.publish(e1) == 1
            assert bus.publish(e2) == 1
            assert bus.publish(e3) == 0
            assert bus.subscriber_count == 0

            # Stream should reach EOF cleanly rather than hanging or skipping events.
            remaining_lines: list[str] = []

            async def _drain() -> None:
                async for line in lines_iter:
                    remaining_lines.append(line)

            await asyncio.wait_for(_drain(), timeout=2.0)
            assert remaining_lines == []


async def test_openapi_registers_sse_and_heartbeat_schemas_without_touching_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """app.openapi() exposes SSEEvent, HeartbeatPayload, and /api/events without touching disk."""
    uncreated_db = tmp_path / "never_created" / "faren.db"
    monkeypatch.setenv("FAREN_DB_PATH", str(uncreated_db))

    app = create_app(db_path=None)
    offline_schema = app.openapi()

    assert not uncreated_db.parent.exists()
    assert not uncreated_db.exists()
    assert "/api/events" in offline_schema["paths"]
    assert "/api/health" in offline_schema["paths"]

    schemas = offline_schema["components"]["schemas"]
    assert "HealthResponse" in schemas
    assert "SSEEvent" in schemas
    assert "HeartbeatPayload" in schemas
    assert "ToolRegistry" not in schemas
    assert "Skill" not in schemas

    # Live /openapi.json matches offline app.openapi() identically.
    live_app = create_app(db_path=tmp_path / "live.db")
    async with (
        _running_server(live_app) as base_url,
        httpx.AsyncClient(base_url=base_url, trust_env=False) as client,
    ):
        resp = await client.get("/openapi.json")
        assert resp.status_code == 200
        assert resp.json() == offline_schema

        # LocalhostGuardMiddleware still rejects foreign Host on /api/events without leaking subs.
        forbidden = await client.get("/api/events", headers={"Host": "evil.example"})
        assert forbidden.status_code == 403
        assert live_app.state.event_bus.subscriber_count == 0

        # Blank radar_id query parameter returns 422 without leaking subscribers.
        blank_radar = await client.get("/api/events", params={"radar_id": "   "})
        assert blank_radar.status_code == 422
        assert live_app.state.event_bus.subscriber_count == 0


async def test_event_bus_close_all_and_task_cancellation_clean_up_subscribers() -> None:
    """close_all() wakes active subscribers cleanly and task cancellation leaves zero leaks."""
    bus = EventBus(max_queue_size=4)
    sub1 = bus.subscribe()
    sub2 = bus.subscribe(radar_id="rad_1")
    assert bus.subscriber_count == 2

    async def _drain(sub: AsyncIterator[SSEEvent]) -> list[SSEEvent]:
        return [evt async for evt in sub]

    t1 = asyncio.create_task(_drain(sub1))
    t2 = asyncio.create_task(_drain(sub2))
    await asyncio.sleep(0)

    # Cancelling a consumer task immediately removes its subscriber from EventBus.
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    assert bus.subscriber_count == 1

    # close_all() terminates remaining subscribers cleanly.
    assert bus.close_all() == 1
    assert await asyncio.wait_for(t2, timeout=2.0) == []
    assert bus.subscriber_count == 0


def test_event_bus_validation_and_frame_formatting() -> None:
    """EventBus validates arguments and format_sse_frame produces exact spec framing."""
    with pytest.raises(ValueError, match="max_queue_size"):
        EventBus(max_queue_size=0)
    with pytest.raises(ValueError, match="max_queue_size"):
        EventBus(max_queue_size=True)

    bus = EventBus(max_queue_size=4)
    with pytest.raises(ValueError, match="radar_id"):
        bus.subscribe(radar_id="   ")

    event = _make_domain_event("run.started", radar_id="rad_42", payload={"k": "v"})
    frame = format_sse_frame(event)
    assert frame.startswith(f"id: {event.event_id}\nevent: run.started\ndata: ")
    assert frame.endswith("\n\n")
    data_line = frame.splitlines()[2]
    assert data_line.startswith("data: ")
    assert SSEEvent.model_validate_json(data_line.removeprefix("data: ")) == event


async def test_faren_uvicorn_server_handle_exit_closes_open_sse_stream_promptly(
    tmp_path: Path,
) -> None:
    """I1: handle_exit(SIGINT) closes active SSE streams and exits serve() in < 2.0s."""

    class _NoSignalFarenServer(_FarenUvicornServer):
        @contextmanager
        def capture_signals(self) -> Iterator[None]:
            yield

    app = create_app(db_path=tmp_path / "faren.db", heartbeat_interval_s=0.1)
    bus: EventBus = app.state.event_bus

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])

    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=10,
    )
    server = _NoSignalFarenServer(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        start_deadline = asyncio.get_running_loop().time() + 5.0
        while not server.started:
            if serve_task.done():
                serve_task.result()
                raise RuntimeError("uvicorn server exited before starting")
            if asyncio.get_running_loop().time() > start_deadline:
                raise TimeoutError("Timed out waiting for uvicorn server to start")
            await asyncio.sleep(0.01)

        async with (
            httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client,
            client.stream("GET", "/api/events") as response,
        ):
            assert response.status_code == 200
            lines_iter = response.aiter_lines()
            first = await _read_sse_frames(lines_iter, count=1, timeout_s=3.0)
            assert SSEEvent.model_validate_json(first[0]["data"]).type == "system.heartbeat"
            assert bus.subscriber_count == 1

            async def _drain_until_eof() -> None:
                async for _line in lines_iter:
                    pass

            drain_task = asyncio.create_task(_drain_until_eof())
            await asyncio.sleep(0.02)

            shutdown_start = time.monotonic()
            server.handle_exit(signal.SIGINT, None)

            await asyncio.wait_for(drain_task, timeout=2.0)
            await asyncio.wait_for(serve_task, timeout=2.0)
            elapsed_s = time.monotonic() - shutdown_start

        assert elapsed_s < 2.0
        assert bus.subscriber_count == 0
        assert app.state.shutting_down is True
        # EventBus.close_all() remains safely idempotent after shutdown.
        assert bus.close_all() == 0
    finally:
        if not serve_task.done():
            server.force_exit = True
            server.should_exit = True
            bus.close_all()
            try:
                await asyncio.wait_for(serve_task, timeout=3.0)
            except TimeoutError:
                serve_task.cancel()
        sock.close()
