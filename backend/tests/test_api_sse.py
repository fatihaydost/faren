"""Tests for bounded EventBus (C7) and GET /api/events typed SSE stream."""

from __future__ import annotations

import asyncio
import signal
import socket
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from faren.__main__ import _FarenUvicornServer
from faren.api.app import create_app
from faren.api.sse import EventBus, format_sse_frame
from faren.events import (
    AnalystCompletedEvent,
    DiffComputedEvent,
    EventPublisher,
    SSEEvent,
    SystemHeartbeatEvent,
    make_analyst_completed_event,
    make_diff_computed_event,
    make_extract_completed_event,
    make_fetch_completed_event,
    make_run_finished_event,
    make_run_started_event,
    parse_sse_event,
)
from faren.ids import is_valid_ulid, new_ulid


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
    event_type: Literal[
        "run.started",
        "fetch.completed",
        "extract.completed",
        "diff.computed",
        "run.finished",
    ],
    *,
    radar_id: str | None = "rad_1",
    source_id: str = "src_1",
    run_id: str = "run_1",
    new_count: int = 2,
) -> SSEEvent:
    """Create a valid typed M1 domain SSEEvent envelope for testing."""
    if event_type == "run.started":
        return make_run_started_event(
            source_id,
            run_id,
            spec_version=1,
            radar_id=radar_id,
        )
    if event_type == "fetch.completed":
        return make_fetch_completed_event(
            source_id,
            run_id,
            bundle_id="bnd_1",
            document_count=1,
            status="ok",
            radar_id=radar_id,
        )
    if event_type == "extract.completed":
        return make_extract_completed_event(
            source_id,
            run_id,
            status="ok",
            record_count=5,
            fill_rate=1.0,
            radar_id=radar_id,
        )
    if event_type == "diff.computed":
        return make_diff_computed_event(
            source_id,
            run_id,
            baseline=False,
            new_count=new_count,
            changed_count=0,
            gone_count=0,
            bulk_summary=False,
            quarantined=False,
            radar_id=radar_id,
        )
    return make_run_finished_event(
        source_id,
        run_id,
        status="ok",
        records_extracted=5,
        changes_detected=new_count,
        health_state="healthy",
        is_stale=False,
        duration_ms=25.0,
        radar_id=radar_id,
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

    parsed_events: list[SystemHeartbeatEvent] = []
    seqs: list[int] = []
    for frame in frames:
        event = parse_sse_event(frame["data"])
        assert isinstance(event, SystemHeartbeatEvent)
        assert frame["id"] == event.event_id
        assert frame["event"] == "system.heartbeat"
        assert event.v == 1
        assert is_valid_ulid(event.event_id)
        assert event.type == "system.heartbeat"
        assert event.radar_id is None
        assert event.source_id is None
        assert event.run_id is None

        parsed_events.append(event)
        seqs.append(event.payload.seq)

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

    pre_connect_event = _make_domain_event("run.started", radar_id="rad_1")
    last_event_id = new_ulid()
    # Publish before any subscriber connects: M0/M1 must NOT buffer or replay pre-connect events.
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
            initial_event = parse_sse_event(initial_frames[0]["data"])
            assert initial_event.type == "system.heartbeat"

            other_radar_event = _make_domain_event("fetch.completed", radar_id="rad_2")
            source_only_event = _make_domain_event(
                "extract.completed",
                radar_id=None,
                source_id="src_unattached",
            )
            target_event = _make_domain_event("diff.computed", radar_id="rad_1", new_count=2)

            assert bus.publish(other_radar_event) == 0
            assert bus.publish(source_only_event) == 0
            assert bus.publish(target_event) == 1

            next_frames = await _read_sse_frames(lines_iter, count=1, timeout_s=3.0)
            received = parse_sse_event(next_frames[0]["data"])

            assert isinstance(received, DiffComputedEvent)
            assert next_frames[0]["id"] == target_event.event_id
            assert next_frames[0]["event"] == "diff.computed"
            assert received.event_id == target_event.event_id
            assert received.event_id != pre_connect_event.event_id
            assert received.radar_id == "rad_1"
            assert received.payload.new_count == 2

            # M3: analyst.completed events honor ?radar_id=... filtering as well.
            other_analyst = make_analyst_completed_event(
                brief_id="brf_other",
                alert_id="alt_other",
                status="ok",
                headline="Diğer radar özeti",
                item_count=1,
                llm_calls=1,
                total_tokens=90,
                radar_id="rad_2",
                source_id=None,
                run_id=None,
            )
            standalone_analyst = make_analyst_completed_event(
                brief_id="brf_solo",
                alert_id="alt_solo",
                status="fallback_host",
                headline="Bağımsız kaynak özeti",
                item_count=1,
                radar_id=None,
                source_id="src_solo",
                run_id="run_solo",
            )
            target_analyst = make_analyst_completed_event(
                brief_id="brf_rad1",
                alert_id="alt_rad1",
                status="ok",
                headline="Radar 1 değişikliği",
                item_count=2,
                llm_calls=1,
                total_tokens=140,
                radar_id="rad_1",
                source_id=None,
                run_id=None,
            )
            assert bus.publish(other_analyst) == 0
            assert bus.publish(standalone_analyst) == 0
            assert bus.publish(target_analyst) == 1

            analyst_frames = await _read_sse_frames(lines_iter, count=1, timeout_s=3.0)
            received_analyst = parse_sse_event(analyst_frames[0]["data"])
            assert isinstance(received_analyst, AnalystCompletedEvent)
            assert analyst_frames[0]["event"] == "analyst.completed"
            assert received_analyst.radar_id == "rad_1"
            assert received_analyst.payload.brief_id == "brf_rad1"
            assert received_analyst.payload.alert_id == "alt_rad1"
            assert received_analyst.payload.status == "ok"
            assert received_analyst.payload.item_count == 2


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

    e1 = _make_domain_event("run.started")
    e2 = _make_domain_event("extract.completed")
    e3 = _make_domain_event("run.finished")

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
            assert parse_sse_event(first[0]["data"]).type == "system.heartbeat"
            assert bus.subscriber_count == 1

            # Publish 3 events synchronously in one event-loop turn to overflow max_queue_size=2.
            e1 = _make_domain_event("run.started")
            e2 = _make_domain_event("diff.computed")
            e3 = _make_domain_event("run.finished")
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
    """app.openapi() exposes discriminated SSEEvent, M1 DTOs, and /api/events without disk I/O."""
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
    assert "oneOf" in schemas["SSEEvent"]
    assert schemas["SSEEvent"]["discriminator"]["propertyName"] == "type"
    assert "HeartbeatPayload" in schemas
    assert "DiffComputedEvent" in schemas
    assert "RecordsListResponse" in schemas
    assert "ChangeEventsListResponse" in schemas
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


async def test_event_bus_satisfies_domain_event_publisher_protocol() -> None:
    """EventBus satisfies faren.events.EventPublisher both statically and at runtime."""
    bus = EventBus(max_queue_size=4)
    assert isinstance(bus, EventPublisher)
    publisher: EventPublisher = bus

    async with bus.subscribe() as sub:
        event = make_diff_computed_event(
            "src_1",
            "run_1",
            baseline=False,
            new_count=3,
            changed_count=1,
            gone_count=0,
            bulk_summary=False,
            quarantined=False,
        )
        assert publisher.publish(event) == 1
        received = await asyncio.wait_for(anext(sub), timeout=1.0)
        assert isinstance(received, DiffComputedEvent)
        assert received == event


def test_event_bus_validation_and_frame_formatting() -> None:
    """EventBus validates arguments and format_sse_frame produces exact spec framing."""
    with pytest.raises(ValueError, match="max_queue_size"):
        EventBus(max_queue_size=0)
    with pytest.raises(ValueError, match="max_queue_size"):
        EventBus(max_queue_size=True)

    bus = EventBus(max_queue_size=4)
    with pytest.raises(ValueError, match="radar_id"):
        bus.subscribe(radar_id="   ")

    event = _make_domain_event("run.started", radar_id="rad_42")
    frame = format_sse_frame(event)
    assert frame.startswith(f"id: {event.event_id}\nevent: run.started\ndata: ")
    assert frame.endswith("\n\n")
    data_line = frame.splitlines()[2]
    assert data_line.startswith("data: ")
    assert parse_sse_event(data_line.removeprefix("data: ")) == event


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
            assert parse_sse_event(first[0]["data"]).type == "system.heartbeat"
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
