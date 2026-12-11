"""L4 M5 end-to-end tests: Tier 1 Fernet secrets auth, manual edit dry-run, rollback & X-Ray.

- ``@pytest.mark.fixture``: fast non-Docker L4 twin using ``LocalTestRunner`` + real loopback TCP.
- ``@pytest.mark.docker``: real ``DockerSandboxRunner`` (``--network=none``) L4 test verifying
  Fernet-encrypted Tier 1 HTTP auth, manual edit sandbox dry-run, append-only ``v2`` manual
  commit, one-click ``v3`` rollback, and zero secret leakage across SQLite and snapshot files.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import uvicorn
from bs4 import BeautifulSoup
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from faren.api.app import create_app
from faren.fetch.ssrf import FetchPolicy
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox import DockerSandboxConfig, DockerSandboxRunner
from faren.sandbox.base import SnapshotReader
from faren.sandbox.docker_config import SANDBOX_LABEL_KEY, SANDBOX_LABEL_VALUE
from faren.sources.models import ExtractorCode, FetchPlan, SourceSpec
from faren.storage.repositories import (
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM
from faren.testing.local_runner import LocalTestRunner, LogCallback

LOCAL_WRITE_HEADERS: dict[str, str] = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Content-Type": "application/json",
}
LOCAL_READ_HEADERS: dict[str, str] = {
    "Host": "127.0.0.1:8000",
}

_BEARER_SECRET = "Bearer m5-l4-fernet-bearer-secret-90421"
_COOKIE_SECRET = "faren_sess=m5-l4-cookie-secret-77310"

_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True, track_changes=False),
        FieldDef(name="title", type="str", required=True, track_changes=True),
    ]
)

_EXTRACTOR_V1 = """
from bs4 import BeautifulSoup

def extract(reader, log):
    html = reader.read_text(reader.bundle.documents[0])
    soup = BeautifulSoup(html, "lxml")
    out = []
    for li in soup.select("li.item"):
        out.append({"id": li["data-id"], "title": li.get_text(strip=True)})
    return out
""".strip()

_EXTRACTOR_V2 = """
from bs4 import BeautifulSoup

def extract(reader, log):
    html = reader.read_text(reader.bundle.documents[0])
    soup = BeautifulSoup(html, "lxml")
    out = []
    for li in soup.select("li.item"):
        out.append({"id": li["data-id"], "title": "[MANUAL] " + li.get_text(strip=True)})
    return out
""".strip()


@asynccontextmanager
async def _start_auth_loopback_server(
    *,
    expected_auth: str,
    expected_cookie: str,
) -> AsyncIterator[tuple[str, int, list[dict[str, str]]]]:
    """Run a real loopback FastAPI server requiring exact Authorization + Cookie headers."""
    received_headers: list[dict[str, str]] = []
    state = {"version": "v1"}
    site = FastAPI()

    @site.get("/protected", response_model=None)
    async def protected_page(request: Request) -> HTMLResponse | PlainTextResponse:
        received_headers.append(dict(request.headers))
        if (
            request.headers.get("authorization") != expected_auth
            or request.headers.get("cookie") != expected_cookie
        ):
            return PlainTextResponse("Unauthorized", status_code=401)
        extra_item = (
            '<li class="item" data-id="A4">Delta Grant</li>' if state["version"] == "v2" else ""
        )
        html = (
            "<!doctype html><html><body><ul id='grants'>"
            '<li class="item" data-id="A1">Alpha Grant</li>'
            '<li class="item" data-id="A2">Beta Grant</li>'
            '<li class="item" data-id="A3">Gamma Grant</li>'
            f"{extra_item}"
            "</ul></body></html>"
        )
        return HTMLResponse(html)

    @site.post("/mode/{mode}")
    async def set_mode(mode: str) -> dict[str, str]:
        state["version"] = mode
        return {"mode": mode}

    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = int(sock.getsockname()[1])

    config = uvicorn.Config(site, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        base_url = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient() as probe:
            for _ in range(50):
                try:
                    resp = await probe.get(f"{base_url}/protected", timeout=0.5)
                    if resp.status_code == 401:
                        break
                except httpx.HTTPError:
                    await asyncio.sleep(0.05)
        received_headers.clear()
        yield base_url, port, received_headers
    finally:
        server.should_exit = True
        await task
        sock.close()


def _extract_v1_local(reader: SnapshotReader, log: LogCallback) -> list[dict[str, str]]:
    del log
    html = reader.read_text(reader.bundle.documents[0])
    soup = BeautifulSoup(html, "lxml")
    return [
        {"id": str(li["data-id"]), "title": li.get_text(strip=True)}
        for li in soup.select("li.item")
    ]


def _extract_v2_local(reader: SnapshotReader, log: LogCallback) -> list[dict[str, str]]:
    del log
    html = reader.read_text(reader.bundle.documents[0])
    soup = BeautifulSoup(html, "lxml")
    return [
        {"id": str(li["data-id"]), "title": "[MANUAL] " + li.get_text(strip=True)}
        for li in soup.select("li.item")
    ]


def _assert_zero_secret_leaks_on_disk_and_db(
    db_path: Path,
    snapshot_dir: Path,
    secrets: tuple[str, ...],
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        tables = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for table in tables:
            for row in conn.execute(f"SELECT * FROM {table}").fetchall():  # noqa: S608
                serialized = json.dumps([str(v) for v in row])
                for secret in secrets:
                    assert secret not in serialized, f"Secret leaked in SQLite table {table}!"
    finally:
        conn.close()

    for path in snapshot_dir.rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            for secret in secrets:
                assert secret.encode("utf-8") not in raw, f"Secret leaked in snapshot file {path}!"


async def _run_full_m5_e2e_flow(
    *,
    tmp_path: Path,
    use_real_docker: bool,
) -> None:
    async with _start_auth_loopback_server(
        expected_auth=_BEARER_SECRET,
        expected_cookie=_COOKIE_SECRET,
    ) as (site_url, site_port, received_headers):
        db_path = tmp_path / "m5_l4.db"
        snap_dir = tmp_path / "snapshots"
        run_dir = tmp_path / "sandbox-runs"
        master_key_path = tmp_path / "master.key"
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", site_port)}))

        docker_runner: DockerSandboxRunner | None = None
        sandbox_runner: LocalTestRunner | None = None
        if use_real_docker:
            from faren.fetch.snapshot_store import SnapshotStore

            snap_store = SnapshotStore(snap_dir)
            cfg = DockerSandboxConfig.from_env(run_dir)
            docker_runner = DockerSandboxRunner(
                config=cfg,
                reader_factory=snap_store.open_reader,
            )
        else:
            from faren.fetch.snapshot_store import SnapshotStore

            snap_store = SnapshotStore(snap_dir)
            sandbox_runner = LocalTestRunner(
                registry={
                    _EXTRACTOR_V1: _extract_v1_local,
                    _EXTRACTOR_V2: _extract_v2_local,
                },
                reader_factory=snap_store.open_reader,
            )

        app = create_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            sandbox_run_base_dir=run_dir,
            master_key_path=master_key_path,
            fetch_policy=policy,
            docker_runner=docker_runner,
            sandbox_runner=sandbox_runner,
            llm=ForbiddenLLM(),
            analyst_llm=None,
            enable_self_healing=False,
        )

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8000"
            ) as c:
                # 1. Create write-only Fernet secrets (Authorization header + Cookie)
                res_s1 = await c.post(
                    "/api/secrets",
                    headers=LOCAL_WRITE_HEADERS,
                    json={
                        "name": "auth_bearer",
                        "kind": "header",
                        "value": _BEARER_SECRET,
                        "allowed_domains": ["127.0.0.1"],
                    },
                )
                assert res_s1.status_code == 201, res_s1.text
                res_s2 = await c.post(
                    "/api/secrets",
                    headers=LOCAL_WRITE_HEADERS,
                    json={
                        "name": "auth_cookie",
                        "kind": "cookie",
                        "value": _COOKIE_SECRET,
                        "allowed_domains": ["127.0.0.1"],
                    },
                )
                assert res_s2.status_code == 201, res_s2.text

                # 2. Seed scripted code source bound to both Tier 1 secrets
                now = datetime.now(UTC)
                seed_url = f"{site_url}/protected"

                def _seed(conn: sqlite3.Connection) -> None:
                    SourceRepository.insert(
                        conn,
                        SourceRow(
                            source_id="src_auth",
                            name="Protected Grants",
                            seed_url=seed_url,
                            active_spec_version=1,
                            graduation_state="scripted",
                            health_state="healthy",
                            baseline_established=False,
                            schema_locked=True,
                            created_at=now,
                            updated_at=now,
                        ),
                    )
                    spec = SourceSpec(
                        version=1,
                        fetch_plan=FetchPlan(
                            seed_urls=[seed_url],
                            tier="static_http",
                            secret_header_refs={
                                "Authorization": "auth_bearer",
                                "Cookie": "auth_cookie",
                            },
                        ),
                        record_schema=_SCHEMA,
                        record_key=["id"],
                        expectations=Expectations(min_records=1),
                        extractor=ExtractorCode(source=_EXTRACTOR_V1),
                        author="explore",
                        summary="Initial protected extractor",
                    )
                    SourceSpecRepository.insert(conn, "src_auth", spec, created_at=now)

                await app.state.db.run(_seed)

                # 3. Live run over real loopback TCP + real sandbox (0 LLM via ForbiddenLLM!)
                res_run1 = await c.post(
                    "/api/sources/src_auth/run",
                    headers=LOCAL_WRITE_HEADERS,
                    json={},
                )
                assert res_run1.status_code == 200, res_run1.text
                run1 = res_run1.json()
                assert run1["status"] == "ok"
                assert run1["records_extracted"] == 3
                assert len(received_headers) == 1
                assert received_headers[0]["authorization"] == _BEARER_SECRET
                assert received_headers[0]["cookie"] == _COOKIE_SECRET

                # 4. Dry-run manual edit (v2) inside sandbox (read-only)
                res_dry = await c.post(
                    "/api/sources/src_auth/specs/manual",
                    headers=LOCAL_WRITE_HEADERS,
                    json={
                        "extractor": {"kind": "code", "source": _EXTRACTOR_V2},
                        "summary": "Prefix titles with [MANUAL]",
                        "dry_run": True,
                    },
                )
                assert res_dry.status_code == 200, res_dry.text
                dry = res_dry.json()
                assert dry["dry_run_only"] is True
                assert dry["dry_run"]["ok"] is True
                assert dry["dry_run"]["records_extracted"] == 3
                assert dry["dry_run"]["preview_records"][0]["title"] == "[MANUAL] Alpha Grant"

                # 5. Save & activate manual edit -> v2 (author="manual")
                res_save = await c.post(
                    "/api/sources/src_auth/specs/manual",
                    headers=LOCAL_WRITE_HEADERS,
                    json={
                        "extractor": {"kind": "code", "source": _EXTRACTOR_V2},
                        "summary": "Prefix titles with [MANUAL]",
                        "dry_run": False,
                    },
                )
                assert res_save.status_code == 200, res_save.text
                assert res_save.json()["spec"]["version"] == 2
                assert res_save.json()["spec"]["spec"]["author"] == "manual"
                assert res_save.json()["source"]["health_state"] == "healthy"

                # Switch workspace preference to English so Analyst fallback alert emits English!
                res_en = await c.put(
                    "/api/preferences",
                    headers=LOCAL_WRITE_HEADERS,
                    json={"ui_locale": "en"},
                )
                assert res_en.status_code == 200

                # 6. Live run with v2 -> extracts [MANUAL]-prefixed titles & updates records
                res_run2 = await c.post(
                    "/api/sources/src_auth/run",
                    headers=LOCAL_WRITE_HEADERS,
                    json={},
                )
                assert res_run2.status_code == 200, res_run2.text
                assert res_run2.json()["status"] == "ok"
                assert res_run2.json()["changes_detected"] == 3

                res_recs_v2 = await c.get(
                    "/api/sources/src_auth/records", headers=LOCAL_READ_HEADERS
                )
                titles_v2 = sorted(r["data"]["title"] for r in res_recs_v2.json()["records"])
                assert titles_v2 == [
                    "[MANUAL] Alpha Grant",
                    "[MANUAL] Beta Grant",
                    "[MANUAL] Gamma Grant",
                ]

                # 7. Diff v1 -> v2
                res_diff = await c.get(
                    "/api/sources/src_auth/specs/diff",
                    params={"from_version": 1, "to_version": 2},
                    headers=LOCAL_READ_HEADERS,
                )
                assert res_diff.status_code == 200
                assert "[MANUAL]" in res_diff.json()["extractor_unified_diff"]

                # 8. One-click rollback to v1 -> append-only v3 (author="rollback")
                res_rb = await c.post(
                    "/api/sources/src_auth/specs/rollback",
                    headers=LOCAL_WRITE_HEADERS,
                    json={"target_version": 1},
                )
                assert res_rb.status_code == 200, res_rb.text
                assert res_rb.json()["spec"]["version"] == 3
                assert res_rb.json()["spec"]["spec"]["author"] == "rollback"
                assert res_rb.json()["rolled_back_to_version"] == 1

                # 9. Live run with v3 restores original v1 titles cleanly
                res_run3 = await c.post(
                    "/api/sources/src_auth/run",
                    headers=LOCAL_WRITE_HEADERS,
                    json={},
                )
                assert res_run3.status_code == 200, res_run3.text
                res_recs_v3 = await c.get(
                    "/api/sources/src_auth/records", headers=LOCAL_READ_HEADERS
                )
                titles_v3 = sorted(r["data"]["title"] for r in res_recs_v3.json()["records"])
                assert titles_v3 == ["Alpha Grant", "Beta Grant", "Gamma Grant"]

                # 10. Verify X-Ray timeline, snapshots preview, and usage endpoints
                res_xray = await c.get("/api/sources/src_auth/xray", headers=LOCAL_READ_HEADERS)
                assert res_xray.status_code == 200
                xray = res_xray.json()
                assert xray["active_spec_version"] == 3
                assert xray["usage_7d"]["zero_llm_runs_7d"] >= 3
                event_types = {ev["event_type"] for ev in xray["events"]}
                assert {
                    "run.started",
                    "fetch.completed",
                    "extract.completed",
                    "spec.updated",
                    "run.finished",
                }.issubset(event_types)

                res_snaps = await c.get(
                    "/api/sources/src_auth/snapshots", headers=LOCAL_READ_HEADERS
                )
                assert res_snaps.status_code == 200
                latest_bundle = res_snaps.json()["items"][0]["bundle_id"]
                res_prev = await c.get(
                    f"/api/sources/src_auth/snapshots/{latest_bundle}/preview",
                    headers=LOCAL_READ_HEADERS,
                )
                assert res_prev.status_code == 200
                assert "Alpha Grant" in res_prev.json()["preview_text"]

        # 11. Zero secret leakage across ALL SQLite tables and ALL snapshot files on disk!
        _assert_zero_secret_leaks_on_disk_and_db(
            db_path,
            snap_dir,
            (_BEARER_SECRET, _COOKIE_SECRET),
        )


@pytest.mark.fixture
async def test_l4_m5_fixture_auth_manual_edit_and_rollback(tmp_path: Path) -> None:
    """Fast non-Docker L4 twin verifying encrypted auth, manual edit, rollback & X-Ray."""
    await _run_full_m5_e2e_flow(tmp_path=tmp_path, use_real_docker=False)


@pytest.mark.docker
async def test_l4_m5_docker_auth_manual_edit_and_rollback(tmp_path: Path) -> None:
    """Real-Docker L4 verifying Fernet Tier 1 auth, manual edit dry-run, rollback & 0 orphans."""
    await _run_full_m5_e2e_flow(tmp_path=tmp_path, use_real_docker=True)

    # Confirm zero orphan faren-sandbox containers remain after the real Docker run.
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "ps",
        "-aq",
        "--filter",
        f"label={SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await proc.communicate()
    assert proc.returncode == 0
    assert stdout.decode("utf-8").strip() == ""
