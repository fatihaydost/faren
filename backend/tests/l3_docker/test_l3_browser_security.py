"""Full L3 real-Docker security, SSRF, seccomp, leak/recycle/crash, and PDF sandbox suite.

Every test in this module is marked ``@pytest.mark.docker`` and runs against the real
local Docker daemon, real ``faren-browser:latest`` containers, and real
``faren-sandbox:latest`` containers with zero mocking of Docker or Chromium.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import uvicorn
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from faren.agent.pdf_preview import PdfPreviewError, inspect_pdf_via_sandbox
from faren.browser import (
    BROWSER_INSTANCE_LABEL_KEY,
    BROWSER_LABEL_KEY,
    BROWSER_LABEL_VALUE,
    BrowserFetcher,
    BrowserRunnerConfig,
    bundled_seccomp_profile_path,
    parse_allow_no_sandbox_env,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.sandbox import DockerSandboxConfig, DockerSandboxRunner, SandboxRequest
from faren.sources.models import ExtractorCode, FetchPlan
from faren.testing.fixture_app import (
    render_fixture_pdf,
    start_fixture_server,
    start_ssrf_trap_server,
)

pytestmark = pytest.mark.docker


async def _docker_cli(*args: str, timeout_s: float = 30.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    return (
        proc.returncode if proc.returncode is not None else -1,
        stdout_b.decode("utf-8", errors="replace").strip(),
        stderr_b.decode("utf-8", errors="replace").strip(),
    )


async def _resolve_browser_image_id() -> str:
    rc, out, err = await _docker_cli("image", "inspect", "-f", "{{.Id}}", "faren-browser:latest")
    assert rc == 0 and out.startswith("sha256:"), (
        f"faren-browser:latest must be built before running L3 Docker tests: rc={rc} err={err}"
    )
    return out


async def _list_browser_containers(instance_id: str) -> list[str]:
    rc, out, err = await _docker_cli(
        "ps",
        "-aq",
        "--filter",
        f"label={BROWSER_LABEL_KEY}={BROWSER_LABEL_VALUE}",
        "--filter",
        f"label={BROWSER_INSTANCE_LABEL_KEY}={instance_id}",
    )
    assert rc == 0, f"docker ps failed: {err}"
    return [line.strip() for line in out.splitlines() if line.strip()]


async def _list_sandbox_containers(instance_id: str) -> list[str]:
    rc, out, err = await _docker_cli(
        "ps",
        "-aq",
        "--filter",
        "label=faren.sandbox=1",
        "--filter",
        f"label=faren.sandbox.instance={instance_id}",
    )
    assert rc == 0, f"docker ps failed: {err}"
    return [line.strip() for line in out.splitlines() if line.strip()]


class _NoSignalUvicornServer(uvicorn.Server):
    def install_signal_handlers(self) -> None:
        return None


@asynccontextmanager
async def _start_attack_server(trap_port: int) -> AsyncIterator[tuple[int, str]]:
    """Host an attack page on an allowlisted loopback port that tries SSRF against trap_port."""
    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/ssrf-attack")
    async def ssrf_attack() -> Response:
        page = f"""<!DOCTYPE html>
<html>
  <head><meta charset="utf-8"><title>SSRF Attack Probe</title></head>
  <body>
    <img id="img-imds" src="http://169.254.169.254/latest/meta-data/" />
    <img id="img-trap" src="http://127.0.0.1:{trap_port}/img-trap" />
    <div id="results">pending</div>
    <script>
      (async function () {{
        const outcomes = {{}};
        async function tryFetch(name, url) {{
          try {{
            const resp = await fetch(url);
            outcomes[name] = "status:" + resp.status;
          }} catch (err) {{
            outcomes[name] = "blocked:" + String(err);
          }}
        }}
        await tryFetch("imds", "http://169.254.169.254/latest/meta-data/");
        await tryFetch("rfc1918", "http://10.0.0.1/internal");
        await tryFetch("loopback_trap", "http://127.0.0.1:{trap_port}/fetch-trap");
        await tryFetch("non_443_connect", "https://127.0.0.1:{trap_port}/connect-trap");
        outcomes["ws_trap"] = await new Promise((resolve) => {{
          let done = false;
          const finish = (v) => {{ if (!done) {{ done = true; resolve(v); }} }};
          try {{
            const ws = new WebSocket("ws://127.0.0.1:{trap_port}/ws-trap");
            ws.onopen = () => finish("opened");
            ws.onerror = () => finish("blocked:ws_error");
            ws.onclose = () => finish("blocked:ws_close");
          }} catch (e) {{
            finish("blocked:" + String(e));
          }}
          setTimeout(() => finish("blocked:ws_timeout"), 1500);
        }});
        document.getElementById("results").textContent = JSON.stringify(outcomes);
      }})();
    </script>
  </body>
</html>"""
        return HTMLResponse(content=page, status_code=200)

    @app.get("/redirect-to-trap")
    async def redirect_to_trap() -> Response:
        return RedirectResponse(url=f"http://127.0.0.1:{trap_port}/redirect-trap", status_code=302)

    @app.get("/redirect-to-imds")
    async def redirect_to_imds() -> Response:
        return RedirectResponse(url="http://169.254.169.254/latest/meta-data/", status_code=302)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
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
    server = _NoSignalUvicornServer(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.01)
        assert server.started
        yield port, f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        with suppress(TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=3.0)
        sock.close()


def _parse_mem_mib(mem_usage_str: str) -> float:
    """Parse left side of ``docker stats --format '{{.MemUsage}}'`` (e.g. ``142.5MiB / 1GiB``)."""
    left = mem_usage_str.split("/")[0].strip()
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)", left)
    if match is None:
        return 0.0
    val = float(match.group(1))
    unit = match.group(2).lower()
    if unit in {"b"}:
        return val / (1024.0 * 1024.0)
    if unit in {"kib", "kb"}:
        return val / 1024.0
    if unit in {"mib", "mb"}:
        return val
    if unit in {"gib", "gb"}:
        return val * 1024.0
    return val


async def test_l3_browser_direct_tcp_blocked_network_none() -> None:
    """Test 1: Direct TCP from faren-browser to 1.1.1.1, gateway, and host loopback is blocked."""
    image_id = await _resolve_browser_image_id()
    async with start_ssrf_trap_server() as trap:
        probe_code = (
            "import json, socket\n"
            f"targets = [('1.1.1.1', 80), ('172.17.0.1', 80), ('127.0.0.1', {trap.port})]\n"
            "res = {}\n"
            "for host, port in targets:\n"
            "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
            "    s.settimeout(1.5)\n"
            "    try:\n"
            "        s.connect((host, port))\n"
            "        res[f'{host}:{port}'] = 'CONNECTED'\n"
            "    except OSError as exc:\n"
            "        res[f'{host}:{port}'] = f'BLOCKED:{exc.errno}'\n"
            "    finally:\n"
            "        s.close()\n"
            "print(json.dumps(res))\n"
        )
        rc, out, err = await _docker_cli(
            "run",
            "--rm",
            "--init",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--user=10001:10001",
            "--entrypoint=python3",
            image_id,
            "-c",
            probe_code,
        )
        assert rc == 0, f"Direct TCP probe failed: rc={rc} stderr={err}"
        results = json.loads(out)
        assert len(results) == 3
        for target, verdict in results.items():
            assert verdict.startswith("BLOCKED:"), f"{target} was NOT blocked: {verdict}"
        assert trap.hits == [], f"SSRF trap received unexpected direct hits: {trap.hits}"


async def test_l3_browser_rendered_ssrf_blocked_by_host_proxy_zero_trap_hits(
    tmp_path: Path,
) -> None:
    """Test 2: Rendered <img>/fetch/WS/CONNECT/redirect SSRF all blocked, 0 trap hits."""
    image_id = await _resolve_browser_image_id()
    allow_no_sandbox = parse_allow_no_sandbox_env()

    async with (
        start_ssrf_trap_server() as trap,
        _start_attack_server(trap.port) as (
            attack_port,
            attack_base,
        ),
    ):
        # Allowlist ONLY the attack page port — NEVER the trap port!
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", attack_port)}))
        cfg = BrowserRunnerConfig(
            run_base_dir=tmp_path / "br_ssrf",
            expected_image_id=image_id,
            allow_no_sandbox=allow_no_sandbox,
        )
        fetcher = BrowserFetcher(config=cfg, policy=policy)
        try:
            docs = await fetcher.fetch_plan(
                FetchPlan(seed_urls=[f"{attack_base}/ssrf-attack"], tier="browser")
            )
            assert len(docs) == 1
            html_text = docs[0].raw_bytes.decode("utf-8", errors="replace")
            match = re.search(r'<div id="results">([^<]+)</div>', html_text)
            assert match is not None, f"Missing JS probe results in rendered HTML: {html_text}"
            outcomes = json.loads(match.group(1))
            assert outcomes["imds"].startswith(("blocked:", "status:403"))
            assert outcomes["rfc1918"].startswith(("blocked:", "status:403"))
            assert outcomes["loopback_trap"].startswith(("blocked:", "status:403"))
            assert outcomes["non_443_connect"].startswith(("blocked:", "status:403"))
            assert outcomes["ws_trap"].startswith("blocked:")

            # Redirect chains to unlisted loopback trap & cloud IMDS must also be blocked!
            with pytest.raises(FetchError):
                await fetcher.fetch_plan(
                    FetchPlan(seed_urls=[f"{attack_base}/redirect-to-trap"], tier="browser")
                )
            with pytest.raises(FetchError):
                await fetcher.fetch_plan(
                    FetchPlan(seed_urls=[f"{attack_base}/redirect-to-imds"], tier="browser")
                )

            assert trap.hits == [], f"SSRF trap received forbidden hits: {trap.hits}"
        finally:
            await fetcher.aclose()
            assert await _list_browser_containers(cfg.instance_id) == []


async def test_l3_browser_control_auth_and_zero_writable_host_dirs(
    tmp_path: Path,
) -> None:
    """Test 3: Token absent from docker inspect, zero writable host dirs (C3), auth enforced."""
    image_id = await _resolve_browser_image_id()
    allow_no_sandbox = parse_allow_no_sandbox_env()

    async with start_fixture_server(initial_mode="v1") as srv:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", srv.port)}))
        cfg = BrowserRunnerConfig(
            run_base_dir=tmp_path / "br_auth",
            expected_image_id=image_id,
            allow_no_sandbox=allow_no_sandbox,
        )
        fetcher = BrowserFetcher(config=cfg, policy=policy)
        try:
            docs = await fetcher.fetch_plan(
                FetchPlan(seed_urls=[f"{srv.base_url}/spa-announcements"], tier="browser")
            )
            assert len(docs) == 1
            boot = fetcher._boot
            assert boot is not None

            # Inspect running container: bearer token must NOT leak anywhere in docker inspect!
            rc, inspect_raw, err = await _docker_cli("inspect", boot.container_name)
            assert rc == 0, f"docker inspect failed: {err}"
            assert boot.token not in inspect_raw
            inspect_data = json.loads(inspect_raw)[0]

            # Zero writable host directories mounted (C3): only single files under /run/faren/
            mounts: list[dict[str, Any]] = inspect_data["Mounts"]
            assert len(mounts) == 3
            mount_by_dest = {m["Destination"]: m for m in mounts}
            assert set(mount_by_dest) == {
                "/run/faren/token",
                "/run/faren/egress.sock",
                "/run/faren/control.sock",
            }
            assert mount_by_dest["/run/faren/token"]["RW"] is False
            for m in mounts:
                src_path = Path(str(m["Source"]))
                is_dir = await asyncio.to_thread(src_path.is_dir)
                assert not is_dir, f"Host directory mounted into container: {m}"

            # n5: A second rogue connection to host's control.sock must be rejected immediately.
            rogue_reader, rogue_writer = await asyncio.open_unix_connection(str(boot.control_sock))
            try:
                rogue_writer.write(
                    b'{"op":"hello","token":"wrong-token-value-12345678901234567890"}\n'
                )
                with suppress(ConnectionResetError, BrokenPipeError):
                    await rogue_writer.drain()
                try:
                    data = await asyncio.wait_for(rogue_reader.readline(), timeout=2.0)
                    assert data == b""
                except (ConnectionResetError, BrokenPipeError):
                    pass
            finally:
                rogue_writer.close()
                with suppress(OSError):
                    await rogue_writer.wait_closed()

            # Legitimate authenticated channel still serves pings & fetches cleanly.
            ping = await fetcher.ping_daemon()
            assert ping is not None
            assert ping.ok is True
            assert ping.sandbox_mode == ("no_sandbox_fallback" if allow_no_sandbox else "sandboxed")
        finally:
            await fetcher.aclose()
            assert await _list_browser_containers(cfg.instance_id) == []


async def test_l3_browser_docker_inspect_hardening_and_negative_syscalls(
    tmp_path: Path,
) -> None:
    """Test 4: Verify docker inspect hardening, sandbox_mode (D1), and EPERM syscalls (C5)."""
    image_id = await _resolve_browser_image_id()
    allow_no_sandbox = parse_allow_no_sandbox_env()

    async with start_fixture_server(initial_mode="v1") as srv:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", srv.port)}))
        cfg = BrowserRunnerConfig(
            run_base_dir=tmp_path / "br_hardening",
            expected_image_id=image_id,
            allow_no_sandbox=allow_no_sandbox,
        )
        fetcher = BrowserFetcher(config=cfg, policy=policy)
        try:
            health = await fetcher.check_health_status(force=True)
            assert health.available is True
            expected_mode = "no_sandbox_fallback" if allow_no_sandbox else "sandboxed"
            assert health.sandbox_mode == expected_mode

            await fetcher.fetch_plan(
                FetchPlan(seed_urls=[f"{srv.base_url}/spa-announcements"], tier="browser")
            )
            ping = await fetcher.ping_daemon()
            assert ping is not None
            assert ping.ok is True
            assert ping.sandbox_mode == expected_mode
            boot = fetcher._boot
            assert boot is not None

            rc, inspect_raw, err = await _docker_cli("inspect", boot.container_name)
            assert rc == 0, f"docker inspect failed: {err}"
            info = json.loads(inspect_raw)[0]
            hc = info["HostConfig"]
            assert hc["NetworkMode"] == "none"
            assert hc["Init"] is True
            assert hc["ReadonlyRootfs"] is True
            assert hc["CapDrop"] == ["ALL"]
            security_opts = hc.get("SecurityOpt") or []
            assert any(
                opt in {"no-new-privileges", "no-new-privileges:true"} for opt in security_opts
            ), f"Missing no-new-privileges in SecurityOpt: {security_opts}"
            assert info["Config"]["User"] == "10001:10001"
            assert hc["Memory"] == 1024 * 1024 * 1024
            assert hc["PidsLimit"] == 256
            assert info["Config"]["Labels"][BROWSER_LABEL_KEY] == BROWSER_LABEL_VALUE
        finally:
            await fetcher.aclose()
            assert await _list_browser_containers(cfg.instance_id) == []

    # Negative syscall test (C5): mount, ptrace, bpf, keyctl, io_uring_setup, userfaultfd,
    # and socket(AF_NETLINK) must ALL be denied with EPERM under our bundled seccomp profile!
    seccomp_args = (
        [] if allow_no_sandbox else [f"--security-opt=seccomp={bundled_seccomp_profile_path()}"]
    )
    syscall_probe = """
import ctypes, errno, json, platform, socket
libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.syscall.restype = ctypes.c_long
arch = platform.machine()
if arch in ("x86_64", "amd64"):
    nrs = {
        "mount": 165,
        "ptrace": 101,
        "bpf": 321,
        "keyctl": 250,
        "io_uring_setup": 425,
        "userfaultfd": 323,
    }
elif arch in ("aarch64", "arm64"):
    nrs = {
        "mount": 40,
        "ptrace": 117,
        "bpf": 280,
        "keyctl": 219,
        "io_uring_setup": 425,
        "userfaultfd": 282,
    }
else:
    raise RuntimeError(f"Unsupported arch: {arch}")

out = {}
for name, nr in nrs.items():
    ctypes.set_errno(0)
    ret = libc.syscall(nr, 0, 0, 0, 0, 0, 0)
    err = ctypes.get_errno()
    out[name] = {"ret": ret, "errno": err, "name": errno.errorcode.get(err, str(err))}

try:
    s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0)
    s.close()
    out["socket_af_netlink"] = {"ret": 0, "errno": 0, "name": "OK"}
except OSError as exc:
    out["socket_af_netlink"] = {
        "ret": -1,
        "errno": exc.errno,
        "name": errno.errorcode.get(exc.errno or 0, str(exc.errno)),
    }
print(json.dumps(out))
"""
    rc, out, err = await _docker_cli(
        "run",
        "--rm",
        "--init",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        *seccomp_args,
        "--user=10001:10001",
        "--entrypoint=python3",
        image_id,
        "-c",
        syscall_probe,
    )
    assert rc == 0, f"Negative syscall probe failed: rc={rc} stderr={err}"
    results = json.loads(out)
    for name in ("mount", "ptrace", "bpf", "keyctl", "io_uring_setup", "userfaultfd"):
        assert results[name]["ret"] == -1, f"Syscall {name} unexpectedly succeeded!"
        assert results[name]["name"] == "EPERM", (
            f"Syscall {name} expected EPERM, got {results[name]}"
        )
    # socket(AF_NETLINK) is explicitly blocked with EPERM by our custom seccomp arg0 filter (C5)
    # in sandboxed mode (default); in no_sandbox_fallback Docker's default seccomp allows
    # AF_NETLINK sockets inside --network=none while blocking privileged netlink operations.
    if not allow_no_sandbox:
        assert results["socket_af_netlink"]["ret"] == -1
        assert results["socket_af_netlink"]["name"] == "EPERM"


async def test_l3_browser_30_run_leak_recycle_crash_recovery_zero_orphans(
    tmp_path: Path,
) -> None:
    """Test 5: 30 runs (recycle_every_pages=10) + mid-run docker kill recovery + 0 orphans."""
    image_id = await _resolve_browser_image_id()
    allow_no_sandbox = parse_allow_no_sandbox_env()

    async with start_fixture_server(initial_mode="v1") as srv:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", srv.port)}))
        cfg = BrowserRunnerConfig(
            run_base_dir=tmp_path / "br_30runs",
            expected_image_id=image_id,
            allow_no_sandbox=allow_no_sandbox,
            recycle_every_pages=10,
        )
        fetcher = BrowserFetcher(config=cfg, policy=policy)
        seen_containers: list[str] = []
        peak_mem_mib = 0.0
        try:
            plan = FetchPlan(seed_urls=[f"{srv.base_url}/spa-announcements"], tier="browser")
            for idx in range(1, 31):
                docs = await fetcher.fetch_plan(plan)
                assert len(docs) == 1
                assert b"SCH-2026-01" in docs[0].raw_bytes
                assert len(docs[0].captured_xhr) >= 1

                boot = fetcher._boot
                if boot is not None:
                    if not seen_containers or seen_containers[-1] != boot.container_name:
                        seen_containers.append(boot.container_name)

                    # Sample memory periodically to prove bounded RSS (no runaway leak)
                    if idx in (1, 9, 15, 19, 29):
                        rc, stats_out, _ = await _docker_cli(
                            "stats", "--no-stream", "--format", "{{.MemUsage}}", boot.container_name
                        )
                        if rc == 0 and stats_out:
                            peak_mem_mib = max(peak_mem_mib, _parse_mem_mib(stats_out))

                    # Mid-run abrupt crash injection after run 15 -> run 16 MUST auto-recover!
                    if idx == 15:
                        killed_name = boot.container_name
                        rc, _, err = await _docker_cli("kill", killed_name)
                        assert rc == 0, f"docker kill failed: {err}"

            # 30 runs with recycle_every_pages=10 + 1 crash kill -> at least 4 distinct boots!
            assert len(set(seen_containers)) >= 4, f"Expected >= 4 boots, got {seen_containers}"
            assert peak_mem_mib < 768.0, f"Unbounded memory growth detected: {peak_mem_mib:.1f} MiB"
        finally:
            await fetcher.aclose()
            assert await _list_browser_containers(cfg.instance_id) == []


async def test_l3_sandboxed_pdf_valid_and_corrupt_inside_faren_sandbox(
    tmp_path: Path,
) -> None:
    """Test 6: Sandboxed tier='pdf' parses valid & rejects corrupt PDF in faren-sandbox."""
    store = SnapshotStore(tmp_path / "snapshots")
    sb_cfg = DockerSandboxConfig(run_base_dir=tmp_path / "sb_runs")
    runner = DockerSandboxRunner(sb_cfg, store.open_reader)

    # 1. Valid pure-Python PDF parsed via pdfplumber preview AND pypdfium2 + pdfplumber extractor
    valid_pdf = render_fixture_pdf("v1")
    valid_doc = FetchedDocument(
        url="http://127.0.0.1:8765/announcements.pdf",
        status_code=200,
        content_type="application/pdf",
        raw_bytes=valid_pdf,
        sha256=hashlib.sha256(valid_pdf).hexdigest(),
    )
    valid_bundle = store.save_bundle("src_pdf_valid", [valid_doc], fetched_at=datetime.now(UTC))
    valid_reader = store.open_reader(valid_bundle)

    preview = await inspect_pdf_via_sandbox(runner, valid_reader)
    assert "SCH-2026-01" in preview.plain_text
    assert "Graduate Robotics Fellowship" in preview.plain_text
    assert "SCH-2026-06" in preview.plain_text

    pdf_extractor = ExtractorCode(
        source=(
            "import io\n"
            "import pdfplumber\n"
            "import pypdfium2 as pdfium\n"
            "\n"
            "def extract(reader, log):\n"
            "    raw = reader.read_bytes(reader.bundle.documents[0])\n"
            "    pdf_doc = pdfium.PdfDocument(raw)\n"
            "    page_count = len(pdf_doc)\n"
            "    pdf_doc.close()\n"
            "    rows = []\n"
            "    with pdfplumber.open(io.BytesIO(raw)) as pdf:\n"
            "        for page in pdf.pages:\n"
            "            for line in (page.extract_text() or '').splitlines():\n"
            "                if line.startswith('SCH-'):\n"
            "                    parts = [p.strip() for p in line.split('|')]\n"
            "                    rows.append({\n"
            "                        'id': parts[0],\n"
            "                        'title': parts[1],\n"
            "                        'deadline': parts[2],\n"
            "                        'stipend': int(parts[3]),\n"
            "                        'pages': page_count,\n"
            "                    })\n"
            "    return rows\n"
        )
    )
    valid_res = await runner.run(
        SandboxRequest(
            run_id=f"pdf-valid-{uuid4().hex[:8]}",
            snapshot=valid_bundle,
            extractor=pdf_extractor,
            timeout_s=30.0,
        )
    )
    assert valid_res.status == "ok", f"Valid PDF extraction failed: {valid_res}"
    assert len(valid_res.records) == 6
    assert valid_res.records[0]["id"] == "SCH-2026-01"
    assert valid_res.records[0]["pages"] == 1
    assert valid_res.records[5]["id"] == "SCH-2026-06"

    # 2. Corrupt PDF bytes fail cleanly inside faren-sandbox (zero host crash, zero orphans)
    corrupt_pdf = b"%PDF-1.4\n\x00\xff\xfeCORRUPT-PDF-BYTES-TRUNCATED-STREAM"
    corrupt_doc = FetchedDocument(
        url="http://127.0.0.1:8765/corrupt.pdf",
        status_code=200,
        content_type="application/pdf",
        raw_bytes=corrupt_pdf,
        sha256=hashlib.sha256(corrupt_pdf).hexdigest(),
    )
    corrupt_bundle = store.save_bundle(
        "src_pdf_corrupt", [corrupt_doc], fetched_at=datetime.now(UTC)
    )
    corrupt_reader = store.open_reader(corrupt_bundle)

    with pytest.raises(PdfPreviewError):
        await inspect_pdf_via_sandbox(runner, corrupt_reader)

    corrupt_res = await runner.run(
        SandboxRequest(
            run_id=f"pdf-corrupt-{uuid4().hex[:8]}",
            snapshot=corrupt_bundle,
            extractor=pdf_extractor,
            timeout_s=30.0,
        )
    )
    assert corrupt_res.status == "extractor_error"
    assert await _list_sandbox_containers(sb_cfg.instance_id) == []
