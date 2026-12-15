"""Tests for Task 17: idempotent M1 demo seeder, CLI subcommand, and dual-server launcher."""

from __future__ import annotations

import asyncio
import io
import logging
import signal
import socket
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from faren.__main__ import DEFAULT_HOST, DEFAULT_PORT, _FarenUvicornServer, main, parse_args
from faren.api.dto import HealthResponse, RunTriggerResponse, SourceSummaryDTO
from faren.demo import (
    DEFAULT_FIXTURE_PORT,
    DEMO_SOURCE_ID,
    DEMO_SOURCE_NAME,
    build_demo_fetch_policy,
    format_demo_instructions,
    normalize_demo_fixture_ip,
    seed_demo_source,
    serve_demo,
)
from faren.sources.builtin_extractors import FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID
from faren.sources.models import BuiltinExtractorRef
from faren.storage.db import Database
from faren.storage.repositories import SourceRepository, SourceSpecRepository


def _bind_ephemeral_loopback_socket() -> tuple[socket.socket, int]:
    """Bind and listen on an ephemeral 127.0.0.1 TCP socket for collision-free testing."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])
    return sock, port


def _reserve_distinct_free_ports() -> tuple[int, int]:
    """Find two distinct currently free loopback TCP ports for subprocess CLI tests."""
    s1, p1 = _bind_ephemeral_loopback_socket()
    try:
        s2, p2 = _bind_ephemeral_loopback_socket()
        try:
            assert p1 != p2
            return p1, p2
        finally:
            s2.close()
    finally:
        s1.close()


async def test_seed_demo_source_is_idempotent(tmp_path: Path) -> None:
    """Calling seed_demo_source twice creates exactly 1 source + 1 spec v1 and preserves state."""
    assert DEMO_SOURCE_ID == "src_scholarships_demo"
    assert DEMO_SOURCE_NAME == "University Scholarships — Demo"

    db = Database(tmp_path / "demo.db")
    await db.initialize()
    try:
        first_id = await seed_demo_source(db, fixture_base_url="http://127.0.0.1:8765/")
        second_id = await seed_demo_source(db, fixture_base_url="http://127.0.0.1:8765")

        assert first_id == DEMO_SOURCE_ID
        assert second_id == DEMO_SOURCE_ID

        def _inspect(conn: sqlite3.Connection) -> tuple[list[Any], list[Any]]:
            sources = SourceRepository.list_all(conn)
            specs = SourceSpecRepository.list_for_source(conn, DEMO_SOURCE_ID)
            return sources, specs

        sources, specs = await db.run(_inspect)
        assert len(sources) == 1
        source = sources[0]
        assert source.source_id == DEMO_SOURCE_ID
        assert source.name == DEMO_SOURCE_NAME
        assert source.seed_url == "http://127.0.0.1:8765/announcements"
        assert source.active_spec_version == 1
        assert source.graduation_state == "scripted"
        assert source.health_state == "healthy"
        assert source.baseline_established is False
        assert source.consecutive_suspect_runs == 0
        assert source.schema_locked is True

        assert len(specs) == 1
        spec_row = specs[0]
        assert spec_row.version == 1
        assert spec_row.spec.version == 1
        assert spec_row.spec.fetch_plan.seed_urls == ["http://127.0.0.1:8765/announcements"]
        assert isinstance(spec_row.spec.extractor, BuiltinExtractorRef)
        assert spec_row.spec.extractor.builtin_id == FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID

        # Mutate persisted source runtime state; re-seeding must not overwrite or reset it.
        def _mark_baseline_and_suspect(conn: sqlite3.Connection) -> None:
            current = SourceRepository.get(conn, DEMO_SOURCE_ID)
            assert current is not None
            updated = current.model_copy(
                update={
                    "baseline_established": True,
                    "health_state": "suspect",
                    "consecutive_suspect_runs": 1,
                }
            )
            SourceRepository.update(conn, updated)

        await db.run(_mark_baseline_and_suspect)
        third_id = await seed_demo_source(db, fixture_base_url="http://127.0.0.1:8765")
        assert third_id == DEMO_SOURCE_ID

        after = await db.run(lambda conn: SourceRepository.get(conn, DEMO_SOURCE_ID))
        assert after is not None
        assert after.baseline_established is True
        assert after.health_state == "suspect"
        assert after.consecutive_suspect_runs == 1
    finally:
        await db.close()


async def test_seed_demo_source_supports_ipv6_loopback_base_url(tmp_path: Path) -> None:
    """Seeder builds valid IPv6 literal announcements URL when given http://[::1]:port."""
    db = Database(tmp_path / "demo-ipv6.db")
    await db.initialize()
    try:
        source_id = await seed_demo_source(db, fixture_base_url="http://[::1]:8765")
        assert source_id == DEMO_SOURCE_ID
        active_spec = await db.run(lambda conn: SourceSpecRepository.get_active(conn, source_id))
        assert active_spec is not None
        assert active_spec.fetch_plan.seed_urls == ["http://[::1]:8765/announcements"]
    finally:
        await db.close()


def test_demo_cli_rejects_colliding_ports_and_non_loopback_host(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """CLI demo subcommand rejects port collisions & non-loopback hosts while keeping legacy CLI."""
    assert DEFAULT_FIXTURE_PORT == 8765

    # Explicit colliding ports -> SystemExit
    with pytest.raises(SystemExit) as exc_info:
        parse_args(["demo", "--port", "8000", "--fixture-port", "8000"])
    assert exc_info.value.code != 0
    assert "fixture-port" in capsys.readouterr().err.lower()

    # Colliding with default fixture port (8765) -> SystemExit
    with pytest.raises(SystemExit) as exc_info:
        parse_args(["demo", "--port", "8765"])
    assert exc_info.value.code != 0
    capsys.readouterr()

    # Colliding with default API port (8000) -> SystemExit
    with pytest.raises(SystemExit) as exc_info:
        parse_args(["demo", "--fixture-port", "8000"])
    assert exc_info.value.code != 0
    capsys.readouterr()

    # Non-loopback hosts -> SystemExit
    for bad_host in ("0.0.0.0", "::", "192.168.1.5", "evil.example", ""):
        with pytest.raises(SystemExit) as exc_info:
            parse_args(["demo", "--host", bad_host])
        assert exc_info.value.code != 0
        assert "loopback" in capsys.readouterr().err.lower()

    # Default demo args
    demo_defaults = parse_args(["demo"])
    assert demo_defaults.command == "demo"
    assert demo_defaults.host == DEFAULT_HOST == "127.0.0.1"
    assert demo_defaults.port == DEFAULT_PORT == 8000
    assert demo_defaults.fixture_port == 8765
    assert demo_defaults.db_path is None
    assert demo_defaults.heartbeat_interval == 5.0

    # Custom demo args
    db_file = tmp_path / "custom-demo.db"
    demo_custom = parse_args(
        [
            "demo",
            "--host",
            "localhost",
            "--port",
            "8080",
            "--fixture-port",
            "8766",
            "--db-path",
            str(db_file),
            "--heartbeat-interval",
            "2.5",
        ]
    )
    assert demo_custom.command == "demo"
    assert demo_custom.host == "localhost"
    assert demo_custom.port == 8080
    assert demo_custom.fixture_port == 8766
    assert demo_custom.db_path == db_file
    assert demo_custom.heartbeat_interval == 2.5

    # Flags supplied before 'demo' are preserved rather than overwritten by defaults
    demo_pre_flags = parse_args(["--port", "8081", "demo", "--fixture-port", "8767"])
    assert demo_pre_flags.command == "demo"
    assert demo_pre_flags.port == 8081
    assert demo_pre_flags.fixture_port == 8767

    # Backwards-compatible default server invocation (no subcommand)
    legacy = parse_args(["--port", "8000"])
    assert legacy.command is None
    assert legacy.host == "127.0.0.1"
    assert legacy.port == 8000
    assert legacy.db_path is None

    legacy_default = parse_args([])
    assert legacy_default.command is None
    assert legacy_default.host == "127.0.0.1"
    assert legacy_default.port == 8000

    with pytest.raises(SystemExit) as exc_info:
        parse_args(["--host", "0.0.0.0"])
    assert exc_info.value.code != 0
    assert "loopback" in capsys.readouterr().err.lower()


def test_demo_host_normalization_and_fetch_policy() -> None:
    """Loopback host normalization produces literal IPs accepted by FetchPolicy."""
    assert normalize_demo_fixture_ip("127.0.0.1") == "127.0.0.1"
    assert normalize_demo_fixture_ip("localhost") == "127.0.0.1"
    assert normalize_demo_fixture_ip("LOCALHOST") == "127.0.0.1"
    assert normalize_demo_fixture_ip("::1") == "::1"

    localhost_policy = build_demo_fetch_policy(host="localhost", port=8000, fixture_port=8765)
    assert localhost_policy.dev_loopback_allow == frozenset({("127.0.0.1", 8765)})

    ipv6_policy = build_demo_fetch_policy(host="::1", port=8000, fixture_port=8765)
    assert ipv6_policy.dev_loopback_allow == frozenset({("::1", 8765)})

    with pytest.raises(ValueError, match="distinct"):
        build_demo_fetch_policy(host="127.0.0.1", port=8000, fixture_port=8000)

    with pytest.raises(ValueError, match="loopback"):
        build_demo_fetch_policy(host="0.0.0.0", port=8000, fixture_port=8765)


def test_format_demo_instructions_contains_exact_curl_commands_and_recovery_note(
    tmp_path: Path,
) -> None:
    """Startup banner lists run curl, fixture mode toggles, rebaseline note and pin hints."""
    db_file = tmp_path / "faren-demo.db"
    banner = format_demo_instructions(
        api_base_url="http://127.0.0.1:8000",
        fixture_base_url="http://127.0.0.1:8765",
        db_path=db_file,
    )

    assert "http://127.0.0.1:8000/api/sources/src_scholarships_demo/run" in banner
    assert "Origin: http://127.0.0.1:8000" in banner
    assert "Content-Type: application/json" in banner
    assert "'{}'" in banner
    assert str(db_file) in banner
    assert DEMO_SOURCE_ID in banner

    for mode in (
        "v1",
        "v2",
        "v3_keydrift",
        "bulk_rotation",
        "v3_empty",
        "v3_layout",
        "fetch_error_403",
    ):
        assert f'{{"mode":"{mode}"}}' in banner
        assert "http://127.0.0.1:8765/_fixture/mode" in banner

    assert "v3_keydrift" in banner
    assert "rebaseline" in banner
    assert "arrives in M4" not in banner
    assert "Image pins:" in banner
    assert "sandbox build" in banner
    assert "browser build" in banner


def test_main_dispatches_demo_subcommand_and_preserves_legacy_server_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """main(['demo', ...]) routes to run_demo while main(['--port', ...]) runs single server."""
    demo_calls: list[dict[str, Any]] = []
    server_calls: list[dict[str, Any]] = []

    def fake_run_demo(
        *,
        host: str,
        port: int,
        fixture_port: int,
        db_path: Path | None,
        heartbeat_interval_s: float,
    ) -> None:
        demo_calls.append(
            {
                "host": host,
                "port": port,
                "fixture_port": fixture_port,
                "db_path": db_path,
                "heartbeat_interval_s": heartbeat_interval_s,
            }
        )

    def fake_server_run(server: _FarenUvicornServer) -> None:
        server_calls.append({"host": server.config.host, "port": server.config.port})

    import faren.demo as demo_module

    monkeypatch.setattr(demo_module, "run_demo", fake_run_demo)
    monkeypatch.setattr(_FarenUvicornServer, "run", fake_server_run)

    custom_db = tmp_path / "dispatch.db"
    main(
        [
            "demo",
            "--host",
            "localhost",
            "--port",
            "8010",
            "--fixture-port",
            "8770",
            "--db-path",
            str(custom_db),
            "--heartbeat-interval",
            "2.0",
        ]
    )
    assert demo_calls == [
        {
            "host": "localhost",
            "port": 8010,
            "fixture_port": 8770,
            "db_path": custom_db,
            "heartbeat_interval_s": 2.0,
        }
    ]
    assert server_calls == []

    main(["--port", "8011", "--db-path", str(custom_db)])
    assert server_calls == [{"host": "127.0.0.1", "port": 8011}]
    assert len(demo_calls) == 1


async def test_serve_demo_runs_both_servers_executes_real_run_and_shuts_down_cleanly(
    tmp_path: Path,
) -> None:
    """serve_demo seeds DB, runs FarenAI API + fixture together, serves live runs, exits fast."""
    api_sock, api_port = _bind_ephemeral_loopback_socket()
    fixture_sock, fixture_port = _bind_ephemeral_loopback_socket()
    db_path = tmp_path / "serve-demo.db"
    output = io.StringIO()
    ready_event = asyncio.Event()
    servers_ref: dict[str, Any] = {}

    def _on_ready(api_srv: _FarenUvicornServer, fixture_srv: uvicorn.Server) -> None:
        servers_ref["api"] = api_srv
        servers_ref["fixture"] = fixture_srv
        ready_event.set()

    demo_task = asyncio.create_task(
        serve_demo(
            host="localhost",
            port=api_port,
            fixture_port=fixture_port,
            db_path=db_path,
            heartbeat_interval_s=0.1,
            output=output,
            install_signals=False,
            api_sockets=[api_sock],
            fixture_sockets=[fixture_sock],
            on_ready=_on_ready,
        )
    )
    try:
        await asyncio.wait_for(ready_event.wait(), timeout=5.0)
        banner = output.getvalue()
        assert f"http://localhost:{api_port}/api/sources/{DEMO_SOURCE_ID}/run" in banner
        assert f"http://127.0.0.1:{fixture_port}/_fixture/mode" in banner

        api_base = f"http://127.0.0.1:{api_port}"
        fixture_base = f"http://127.0.0.1:{fixture_port}"
        async with httpx.AsyncClient(trust_env=False, timeout=5.0) as client:
            health_resp = await client.get(f"{api_base}/api/health")
            assert health_resp.status_code == 200
            health = HealthResponse.model_validate(health_resp.json())
            assert health.dev_loopback_allow == [f"127.0.0.1:{fixture_port}"]

            sources_resp = await client.get(f"{api_base}/api/sources")
            assert sources_resp.status_code == 200
            summaries = [SourceSummaryDTO.model_validate(item) for item in sources_resp.json()]
            assert len(summaries) == 1
            assert summaries[0].source_id == DEMO_SOURCE_ID
            assert summaries[0].seed_url == f"{fixture_base}/announcements"
            assert summaries[0].graduation_state == "scripted"
            assert summaries[0].health_state == "healthy"

            mode_resp = await client.get(f"{fixture_base}/_fixture/mode")
            assert mode_resp.status_code == 200
            assert mode_resp.json() == {"mode": "v1"}

            # Trigger a real run fetching from the live fixture server!
            run_resp = await client.post(
                f"{api_base}/api/sources/{DEMO_SOURCE_ID}/run",
                headers={
                    "Origin": api_base,
                    "Content-Type": "application/json",
                },
                content=b"{}",
            )
            assert run_resp.status_code == 200
            run_data = RunTriggerResponse.model_validate(run_resp.json())
            assert run_data.source_id == DEMO_SOURCE_ID
            assert run_data.status == "ok"
            assert run_data.records_extracted == 6
            assert run_data.changes_detected == 0

            # Hold an active SSE stream open and confirm coordinated shutdown closes it promptly.
            async with client.stream("GET", f"{api_base}/api/events") as sse_resp:
                assert sse_resp.status_code == 200
                lines = sse_resp.aiter_lines()
                first_line = await asyncio.wait_for(anext(lines), timeout=3.0)
                assert first_line.startswith("id: ")

                async def _drain() -> None:
                    async for _ in lines:
                        pass

                drain_task = asyncio.create_task(_drain())
                shutdown_start = time.monotonic()
                servers_ref["api"].handle_exit(signal.SIGINT, None)
                servers_ref["fixture"].handle_exit(signal.SIGINT, None)

                await asyncio.wait_for(drain_task, timeout=3.0)
                await asyncio.wait_for(demo_task, timeout=3.0)
                assert time.monotonic() - shutdown_start < 3.0
    finally:
        if not demo_task.done():
            demo_task.cancel()
            try:
                await asyncio.wait_for(demo_task, timeout=3.0)
            except (asyncio.CancelledError, TimeoutError):
                pass
        api_sock.close()
        fixture_sock.close()


async def test_seed_demo_source_appends_immutable_spec_version_when_fixture_port_changes(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Re-seeding against a new fixture port appends immutable v2, preserves v1 & runtime state."""
    db = Database(tmp_path / "demo-port-change.db")
    await db.initialize()
    try:
        await seed_demo_source(db, fixture_base_url="http://127.0.0.1:8765")

        # Mutate runtime state before switching fixture port.
        def _mark_runtime_state(conn: sqlite3.Connection) -> None:
            current = SourceRepository.get(conn, DEMO_SOURCE_ID)
            assert current is not None
            SourceRepository.update(
                conn,
                current.model_copy(
                    update={
                        "baseline_established": True,
                        "health_state": "suspect",
                        "consecutive_suspect_runs": 2,
                    }
                ),
            )

        await db.run(_mark_runtime_state)

        with caplog.at_level(logging.WARNING, logger="faren.demo"):
            source_id = await seed_demo_source(db, fixture_base_url="http://127.0.0.1:9000")

        assert source_id == DEMO_SOURCE_ID
        assert any("8765" in rec.message and "9000" in rec.message for rec in caplog.records)

        source_after = await db.run(lambda conn: SourceRepository.get(conn, source_id))
        assert source_after is not None
        assert source_after.seed_url == "http://127.0.0.1:9000/announcements"
        assert source_after.active_spec_version == 2
        assert source_after.schema_locked is True
        assert source_after.baseline_established is True
        assert source_after.health_state == "suspect"
        assert source_after.consecutive_suspect_runs == 2

        specs = await db.run(lambda conn: SourceSpecRepository.list_for_source(conn, source_id))
        assert [row.version for row in specs] == [1, 2]
        # v1 remains 100% immutable!
        assert specs[0].spec.fetch_plan.seed_urls == ["http://127.0.0.1:8765/announcements"]
        # v2 points to the new fixture port with author="manual".
        assert specs[1].spec.version == 2
        assert specs[1].spec.author == "manual"
        assert specs[1].spec.fetch_plan.seed_urls == ["http://127.0.0.1:9000/announcements"]

        active_spec = await db.run(lambda conn: SourceSpecRepository.get_active(conn, source_id))
        assert active_spec is not None
        assert active_spec.version == 2
        assert active_spec.fetch_plan.seed_urls == ["http://127.0.0.1:9000/announcements"]

        # Re-seeding again on the SAME new port 9000 is idempotent (stays at v2, no v3).
        again_id = await seed_demo_source(db, fixture_base_url="http://127.0.0.1:9000")
        assert again_id == DEMO_SOURCE_ID
        specs_after = await db.run(
            lambda conn: SourceSpecRepository.list_for_source(conn, source_id)
        )
        assert [row.version for row in specs_after] == [1, 2]
    finally:
        await db.close()


async def test_serve_demo_stops_peer_server_when_one_server_exits_early(
    tmp_path: Path,
) -> None:
    """If the fixture server exits early, serve_demo promptly shuts down FarenAI API too."""
    api_sock, api_port = _bind_ephemeral_loopback_socket()
    fixture_sock, fixture_port = _bind_ephemeral_loopback_socket()
    db_path = tmp_path / "peer-shutdown.db"
    output = io.StringIO()
    ready_event = asyncio.Event()
    servers_ref: dict[str, Any] = {}

    def _on_ready(api_srv: _FarenUvicornServer, fixture_srv: uvicorn.Server) -> None:
        servers_ref["api"] = api_srv
        servers_ref["fixture"] = fixture_srv
        ready_event.set()

    demo_task = asyncio.create_task(
        serve_demo(
            host="127.0.0.1",
            port=api_port,
            fixture_port=fixture_port,
            db_path=db_path,
            heartbeat_interval_s=0.1,
            output=output,
            install_signals=False,
            api_sockets=[api_sock],
            fixture_sockets=[fixture_sock],
            on_ready=_on_ready,
        )
    )
    try:
        await asyncio.wait_for(ready_event.wait(), timeout=5.0)
        # Stop ONLY the fixture server; peer shutdown must stop FarenAI API cleanly.
        servers_ref["fixture"].should_exit = True
        await asyncio.wait_for(demo_task, timeout=3.0)
        assert servers_ref["api"].should_exit is True
    finally:
        if not demo_task.done():
            demo_task.cancel()
            try:
                await asyncio.wait_for(demo_task, timeout=3.0)
            except (asyncio.CancelledError, TimeoutError):
                pass
        api_sock.close()
        fixture_sock.close()


@pytest.mark.parametrize("exit_signal", [signal.SIGINT, signal.SIGTERM])
async def test_faren_demo_console_script_starts_and_exits_cleanly_on_signal(
    tmp_path: Path,
    exit_signal: signal.Signals,
) -> None:
    """Installed `faren demo` console script serves both apps and exits 0 on SIGINT/SIGTERM."""
    faren_bin = Path(sys.executable).with_name("faren")
    assert faren_bin.is_file(), (
        f"Expected console script {faren_bin} from [project.scripts] faren = 'faren.__main__:main'"
    )

    api_port, fixture_port = _reserve_distinct_free_ports()
    db_path = tmp_path / f"subprocess-demo-{exit_signal.name.lower()}.db"
    proc = await asyncio.create_subprocess_exec(
        str(faren_bin),
        "demo",
        "--port",
        str(api_port),
        "--fixture-port",
        str(fixture_port),
        "--db-path",
        str(db_path),
        "--heartbeat-interval",
        "0.2",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        api_base = f"http://127.0.0.1:{api_port}"
        fixture_base = f"http://127.0.0.1:{fixture_port}"
        deadline = time.monotonic() + 10.0
        async with httpx.AsyncClient(trust_env=False, timeout=1.0) as client:
            while True:
                if proc.returncode is not None:
                    stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=2.0)
                    raise AssertionError(
                        f"faren demo exited prematurely (rc={proc.returncode}):\n"
                        f"STDOUT:\n{stdout_b.decode()}\nSTDERR:\n{stderr_b.decode()}"
                    )
                try:
                    h_resp = await client.get(f"{api_base}/api/health")
                    f_resp = await client.get(f"{fixture_base}/_fixture/mode")
                    if h_resp.status_code == 200 and f_resp.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError("Timed out waiting for `faren demo` servers to start")
                await asyncio.sleep(0.05)

            # Confirm an open SSE connection does not hang SIGINT/SIGTERM shutdown.
            async with client.stream("GET", f"{api_base}/api/events") as sse_resp:
                assert sse_resp.status_code == 200
                first_line = await asyncio.wait_for(anext(sse_resp.aiter_lines()), timeout=3.0)
                assert first_line.startswith("id: ")

                proc.send_signal(exit_signal)
                return_code = await asyncio.wait_for(proc.wait(), timeout=5.0)
                assert return_code == 0

        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=2.0)
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        assert f"{api_base}/api/sources/{DEMO_SOURCE_ID}/run" in stdout, (
            f"Missing run trigger curl in stdout:\n{stdout}\nSTDERR:\n{stderr}"
        )
        assert f"{fixture_base}/_fixture/mode" in stdout
        assert "v3_keydrift" in stdout
        assert "rebaseline" in stdout
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
