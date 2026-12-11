"""L1 tests for M4b Task 4: BrowserFetcher lifecycle, reversed control server, C3/C6/D1/D5/n5."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from faren.browser.config import (
    BROWSER_INSTANCE_LABEL_KEY,
    BROWSER_LABEL,
    MAX_CONTROL_REPLY_BYTES,
    BrowserRunnerConfig,
)
from faren.browser.fetcher import BrowserFetcher
from faren.fetch.http_fetcher import FetchError
from faren.fetch.ssrf import FetchPolicy
from faren.sources.models import FetchPlan

_FAKE_IMAGE_ID = "sha256:" + ("a" * 64)


class _StaticResolver:
    async def resolve(self, host: str, port: int) -> list[str]:
        del host, port
        return ["93.184.216.34"]


class _FakeDaemonHarness:
    """In-process fake container connecting OUT to the real host control.sock."""

    def __init__(self) -> None:
        self.boots: list[Path] = []
        self.killed_containers: list[str] = []
        self.docker_commands: list[list[str]] = []
        self.orphan_ids: list[str] = []
        self.image_present: bool = True
        self.docker_available: bool = True
        self.wrong_token_next: bool = False
        self.oversized_reply_next: bool = False
        self.crash_on_fetch_calls: set[int] = set()
        self.fetch_delay_s: float = 0.0
        self.active_fetches: int = 0
        self.peak_concurrent_fetches: int = 0
        self.fetch_call_count: int = 0
        self.tasks: list[asyncio.Task[None]] = []
        self._container_to_task: dict[str, asyncio.Task[None]] = {}

    async def exec_docker(self, argv: Sequence[str], timeout_s: float) -> tuple[int, str, str]:
        del timeout_s
        cmd = list(argv)
        self.docker_commands.append(cmd)
        if not self.docker_available:
            return 1, "", "Cannot connect to the Docker daemon"

        if len(cmd) >= 3 and cmd[1] == "image" and cmd[2] == "inspect":
            if self.image_present:
                return 0, _FAKE_IMAGE_ID + "\n", ""
            return 1, "", "No such image"

        if len(cmd) >= 2 and cmd[1] == "ps":
            return 0, "\n".join(self.orphan_ids) + ("\n" if self.orphan_ids else ""), ""

        if len(cmd) >= 3 and cmd[1] == "rm":
            for cid in cmd[3:]:
                self.killed_containers.append(cid)
                task = self._container_to_task.pop(cid, None)
                if task is not None and not task.done():
                    task.cancel()
            return 0, "", ""

        if len(cmd) >= 2 and cmd[1] == "run":
            name_idx = cmd.index("--name") + 1
            cname = cmd[name_idx]
            control_mount = next(v for v in cmd if v.endswith(":/run/faren/control.sock"))
            boot_dir = Path(control_mount.split(":", 1)[0]).parent
            self.boots.append(boot_dir)
            sandbox_mode = (
                "no_sandbox_fallback" if "FAREN_BROWSER_NO_SANDBOX=1" in cmd else "sandboxed"
            )
            task = asyncio.create_task(self._run_daemon(boot_dir, sandbox_mode))
            self.tasks.append(task)
            self._container_to_task[cname] = task
            return 0, f"cid_{cname}\n", ""

        return 0, "", ""

    async def _run_daemon(self, boot_dir: Path, sandbox_mode: str) -> None:
        token = (boot_dir / "token").read_text(encoding="ascii").strip()
        if self.wrong_token_next:
            self.wrong_token_next = False
            token = "WRONG_TOKEN_" + ("z" * 40)

        reader, writer = await asyncio.open_unix_connection(
            str(boot_dir / "control.sock"),
            limit=MAX_CONTROL_REPLY_BYTES + 1024,
        )
        pages_served = 0
        try:
            hello = {"op": "hello", "token": token, "sandbox_mode": sandbox_mode}
            writer.write((json.dumps(hello) + "\n").encode("ascii"))
            await writer.drain()

            while True:
                line = await reader.readline()
                if not line:
                    return
                cmd = json.loads(line)
                req_id = cmd["id"]
                op = cmd["op"]
                if op == "shutdown":
                    writer.write((json.dumps({"id": req_id, "ok": True}) + "\n").encode("ascii"))
                    await writer.drain()
                    return
                if op == "health":
                    reply: dict[str, Any] = {
                        "id": req_id,
                        "ok": True,
                        "pages_served": pages_served,
                        "sandbox_mode": sandbox_mode,
                    }
                    writer.write((json.dumps(reply) + "\n").encode("ascii"))
                    await writer.drain()
                    continue
                if op == "fetch":
                    self.fetch_call_count += 1
                    call_no = self.fetch_call_count
                    if call_no in self.crash_on_fetch_calls:
                        # Simulate abrupt container crash / OOM disconnect mid-fetch.
                        return
                    if self.oversized_reply_next:
                        self.oversized_reply_next = False
                        giant = b'{"id":"' + req_id.encode("ascii") + b'","pad":"'
                        giant += b"A" * (MAX_CONTROL_REPLY_BYTES + 2048)
                        giant += b'"}\n'
                        writer.write(giant)
                        await writer.drain()
                        return

                    self.active_fetches += 1
                    self.peak_concurrent_fetches = max(
                        self.peak_concurrent_fetches, self.active_fetches
                    )
                    try:
                        if self.fetch_delay_s > 0:
                            await asyncio.sleep(self.fetch_delay_s)
                        pages_served += 1
                        html = f"<html><body>page {pages_served} for {cmd['url']}</body></html>"
                        reply = {
                            "id": req_id,
                            "ok": True,
                            "url": cmd["url"],
                            "status_code": 200,
                            "content_type": "text/html; charset=utf-8",
                            "html_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                            "captured_xhr": [],
                            "pages_served": pages_served,
                        }
                        writer.write((json.dumps(reply) + "\n").encode("ascii"))
                        await writer.drain()
                    finally:
                        self.active_fetches -= 1
        except (asyncio.CancelledError, ConnectionError, OSError):
            return
        finally:
            writer.close()

    async def cleanup(self) -> None:
        for task in self.tasks:
            if not task.done():
                task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)


def _make_fetcher(
    tmp_path: Path,
    harness: _FakeDaemonHarness,
    *,
    recycle_every_pages: int = 25,
    allow_no_sandbox: bool = False,
    clock: Any = None,
    health_cache_ttl_s: float = 30.0,
) -> BrowserFetcher:
    config = BrowserRunnerConfig(
        run_base_dir=tmp_path / "browser-runs",
        expected_image_id=_FAKE_IMAGE_ID,
        recycle_every_pages=recycle_every_pages,
        allow_no_sandbox=allow_no_sandbox,
    )
    return BrowserFetcher(
        config=config,
        policy=FetchPolicy(),
        resolver=_StaticResolver(),
        docker_exec=harness.exec_docker,
        clock=clock,
        health_cache_ttl_s=health_cache_ttl_s,
    )


async def test_browser_fetcher_serializes_concurrent_fetches_via_semaphore_1(
    tmp_path: Path,
) -> None:
    harness = _FakeDaemonHarness()
    harness.fetch_delay_s = 0.05
    fetcher = _make_fetcher(tmp_path, harness)
    try:
        plan_a = FetchPlan(seed_urls=["https://example.org/a"], tier="browser")
        plan_b = FetchPlan(seed_urls=["https://example.org/b"], tier="browser")
        plan_c = FetchPlan(seed_urls=["https://example.org/c"], tier="browser")

        results = await asyncio.gather(
            fetcher.fetch_plan(plan_a),
            fetcher.fetch_plan(plan_b),
            fetcher.fetch_plan(plan_c),
        )
        assert len(results) == 3
        assert harness.peak_concurrent_fetches == 1
        assert len(harness.boots) == 1
        # Verify single-connection invariant (n5): a second rogue connection is closed immediately.
        boot_dir = harness.boots[0]
        r2, w2 = await asyncio.open_unix_connection(str(boot_dir / "control.sock"))
        try:
            try:
                w2.write(b'{"op":"hello","token":"x","sandbox_mode":"sandboxed"}\n')
                await w2.drain()
                eof_data = await asyncio.wait_for(r2.read(16), timeout=2.0)
                assert eof_data == b""
            except (ConnectionResetError, BrokenPipeError):
                pass
        finally:
            w2.close()
        # Original authenticated daemon remains healthy after rejecting rogue connection.
        ping = await fetcher.ping_daemon()
        assert ping is not None
        assert ping.pages_served == 3
    finally:
        await fetcher.aclose()
        await harness.cleanup()


async def test_browser_fetcher_rejects_wrong_hello_token_and_oversized_control_reply(
    tmp_path: Path,
) -> None:
    harness = _FakeDaemonHarness()
    fetcher = _make_fetcher(tmp_path, harness)
    try:
        plan = FetchPlan(seed_urls=["https://example.org/spa"], tier="browser")

        # 1. Wrong bearer token -> rejected immediately & container killed (C3).
        harness.wrong_token_next = True
        with pytest.raises(FetchError) as exc_auth:
            await fetcher.fetch_plan(plan)
        assert exc_auth.value.code == "browser_unavailable"
        assert len(harness.killed_containers) >= 1

        # 2. Oversized (> 16 MiB) control reply -> rejected & container torn down (C3).
        harness.oversized_reply_next = True
        with pytest.raises(FetchError) as exc_big:
            await fetcher.fetch_plan(plan)
        assert exc_big.value.code == "response_too_large"
        assert len(harness.killed_containers) >= 2
    finally:
        await fetcher.aclose()
        await harness.cleanup()


async def test_browser_fetcher_auto_recycles_at_page_limit_and_restarts_on_socket_rebind(
    tmp_path: Path,
) -> None:
    harness = _FakeDaemonHarness()
    fetcher = _make_fetcher(tmp_path, harness, recycle_every_pages=2)
    try:
        plan = FetchPlan(seed_urls=["https://example.org/page"], tier="browser")

        # Fetches 1 & 2 share boot #1; fetch 2 triggers auto-recycle at page limit 2.
        await fetcher.fetch_plan(plan)
        await fetcher.fetch_plan(plan)
        assert len(harness.boots) == 1

        # Fetch 3 boots fresh container #2.
        await fetcher.fetch_plan(plan)
        assert len(harness.boots) == 2

        # C6 socket-inode invariant: removing/replacing egress.sock forces container restart.
        second_boot_dir = harness.boots[1]
        (second_boot_dir / "egress.sock").unlink()
        await fetcher.fetch_plan(plan)
        assert len(harness.boots) == 3
    finally:
        await fetcher.aclose()
        await harness.cleanup()


async def test_browser_fetcher_recovers_from_daemon_crash_and_reaps_instance_orphans(
    tmp_path: Path,
) -> None:
    harness = _FakeDaemonHarness()
    harness.orphan_ids = ["orphan_br_1", "orphan_br_2"]
    fetcher = _make_fetcher(tmp_path, harness)
    try:
        # 1. Startup orphan reaping targets ONLY this instance's label.
        reaped = await fetcher.reap_orphans()
        assert reaped == ["orphan_br_1", "orphan_br_2"]
        ps_cmd = next(c for c in harness.docker_commands if len(c) > 1 and c[1] == "ps")
        assert f"label={BROWSER_LABEL}" in ps_cmd
        assert f"label={BROWSER_INSTANCE_LABEL_KEY}={fetcher.config.instance_id}" in ps_cmd
        assert "orphan_br_1" in harness.killed_containers
        assert "orphan_br_2" in harness.killed_containers

        # 2. Abrupt crash mid-fetch -> fetcher tears down dead container and recovers cleanly.
        harness.crash_on_fetch_calls = {1}
        docs = await fetcher.fetch_plan(
            FetchPlan(seed_urls=["https://example.org/recover"], tier="browser")
        )
        assert len(docs) == 1
        assert b"https://example.org/recover" in docs[0].raw_bytes
        assert len(harness.boots) == 2
    finally:
        await fetcher.aclose()
        await harness.cleanup()


async def test_browser_fetcher_returns_browser_unavailable_and_caches_health_status(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    now_t = [100.0]
    harness = _FakeDaemonHarness()
    harness.image_present = False

    fetcher = _make_fetcher(
        tmp_path,
        harness,
        allow_no_sandbox=True,
        clock=lambda: now_t[0],
        health_cache_ttl_s=30.0,
    )
    try:
        # D1: warning logged when no_sandbox_fallback is enabled.
        assert any("no_sandbox_fallback" in rec.message for rec in caplog.records)

        # Missing image -> browser_unavailable + unavailable health status.
        status_1 = await fetcher.check_health_status()
        assert status_1.available is False
        assert status_1.sandbox_mode == "unavailable"
        inspect_calls_after_1 = sum(
            1 for c in harness.docker_commands if len(c) >= 3 and c[1] == "image"
        )
        assert inspect_calls_after_1 == 1

        # D5: Repeated health checks inside TTL make ZERO extra Docker calls.
        for _ in range(5):
            cached = await fetcher.check_health_status()
            assert cached.available is False
        assert (
            sum(1 for c in harness.docker_commands if len(c) >= 3 and c[1] == "image")
            == inspect_calls_after_1
        )

        with pytest.raises(FetchError) as exc_unavail:
            await fetcher.fetch_plan(
                FetchPlan(seed_urls=["https://example.org/spa"], tier="browser")
            )
        assert exc_unavail.value.code == "browser_unavailable"

        # n5: After TTL expires and image is built, health picks up availability without restart!
        harness.image_present = True
        now_t[0] += 31.0
        status_2 = await fetcher.check_health_status()
        assert status_2.available is True
        assert status_2.sandbox_mode == "no_sandbox_fallback"
    finally:
        await fetcher.aclose()
        await harness.cleanup()
