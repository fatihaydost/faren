"""L4 real-Docker and non-Docker fixture end-to-end M2c graduation test suites.

This module provides two complementary zero-mock L4 integration suites over real loopback TCP
sockets, real ``Tier1HttpFetcher`` with narrow ``FetchPolicy(dev_loopback_allow=...)``, real
SQLite WAL persistence, real on-disk ``SnapshotStore``, real FastAPI + ``LocalhostGuardMiddleware``,
and deterministic ``LLMRouter`` backed by ``FakeLLM`` (zero external network calls):

1. ``@pytest.mark.docker`` (runs in CI ``L3 Docker Security``): executes Explorer-authored Python
   extractors inside real ``--network=none`` ``DockerSandboxRunner`` containers pinned to the
   built ``faren-sandbox`` image and Image ID.
2. ``@pytest.mark.fixture`` (runs in CI ``Backend``): non-Docker twin strictly using
   ``LocalTestRunner`` from ``faren.testing`` with pre-authored Python callables (zero host
   dynamic code evaluation).
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from faren.__main__ import _FarenUvicornServer
from faren.agent.canary import CanaryExtractionResponse
from faren.agent.expectations import build_clamped_fetch_plan
from faren.agent.models import (
    ExplorerActionEnvelope,
    FinishAction,
    InspectAction,
    ProposeSpecAction,
)
from faren.api.app import create_app
from faren.api.dto import (
    ChangeEventsListResponse,
    ExploreApproveResponse,
    ExploreSessionDTO,
    ExploreStartResponse,
    HealthResponse,
    ProbationStatusResponse,
    RecordsListResponse,
    ReplayVerificationResponse,
    RunTriggerResponse,
    SourceDetailDTO,
)
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.llm.fake import FakeLLM, FakeStep
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRunner, SnapshotReader
from faren.sandbox.docker_config import (
    DEFAULT_DOCKER_BIN,
    DEFAULT_SANDBOX_IMAGE_REF,
    FAREN_DOCKER_BIN_ENV,
    SANDBOX_INSTANCE_LABEL_KEY,
    SANDBOX_LABEL_KEY,
    SANDBOX_LABEL_VALUE,
    DockerSandboxConfig,
    validate_image_id,
)
from faren.sandbox.docker_runner import DockerSandboxRunner
from faren.sandbox.image_builder import (
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    FAREN_SANDBOX_IMAGE_ENV,
    SANDBOX_IMAGE_ID_FILENAME,
    write_persisted_sandbox_image_id,
)
from faren.sources.builtin_extractors import extract_fixture_announcements
from faren.storage.repositories import (
    ChangeEventRepository,
    RecordRepository,
    RunRepository,
    SnapshotRepository,
    SourceRepository,
)
from faren.testing.fixture_app import FixtureMode, FixtureServerHandle, start_fixture_server
from faren.testing.forbidden_llm import ForbiddenLLM
from faren.testing.local_runner import LocalTestRunner, LogCallback

_STARTUP_TIMEOUT_S: float = 5.0
_SHUTDOWN_TIMEOUT_S: float = 5.0
_DOCKER_CLI_TIMEOUT_S: float = 15.0
_DOCKER_WAIT_TIMEOUT_S: float = 60.0
_FIXTURE_WAIT_TIMEOUT_S: float = 15.0

_EXPLORER_TARGET_NAME: str = "fake-explorer"
_CANARY_PRIMARY_TARGET_NAME: str = "fake-canary-1"
_CANARY_SECONDARY_TARGET_NAME: str = "fake-canary-2"

_DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE: str = """\
from urllib.parse import urljoin
from bs4 import BeautifulSoup


def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    container = soup.select_one("section#announcements-list")
    if container is None:
        raise ValueError("Missing required container section#announcements-list")

    records = []
    for card in container.select("article.announcement-card"):
        link = card.select_one("h3.announcement-title a.announcement-link")
        deadline_el = card.select_one("span.announcement-deadline")
        stipend_el = card.select_one("span.announcement-stipend")
        views_el = card.select_one("span.announcement-views")
        if link is None or deadline_el is None or stipend_el is None:
            continue
        href = (link.get("href") or "").strip()
        views_text = " ".join(views_el.get_text().split()) if views_el is not None else None
        records.append(
            {
                "id": (card.get("data-id") or "").strip(),
                "title": " ".join(link.get_text().split()),
                "deadline": " ".join(deadline_el.get_text().split()),
                "stipend": int(stipend_el.get_text().strip()),
                "url": urljoin(doc.url, href),
                "views_text": views_text or None,
            }
        )

    log("info", f"parsed {len(records)} scholarship cards dynamically")
    return records
"""

_MEMORIZED_V1_ROWS: tuple[dict[str, Any], ...] = (
    {
        "id": "SCH-2026-01",
        "title": "Graduate Robotics Fellowship",
        "deadline": "2026-10-15",
        "stipend": 2200,
        "href": "/announcements/SCH-2026-01",
        "views_text": "142 views",
    },
    {
        "id": "SCH-2026-02",
        "title": "Clean Energy Research Grant",
        "deadline": "2026-10-30",
        "stipend": 1500,
        "href": "/announcements/SCH-2026-02",
        "views_text": "98 views",
    },
    {
        "id": "SCH-2026-03",
        "title": "Computational Biology Scholarship",
        "deadline": "2026-11-05",
        "stipend": 1750,
        "href": "/announcements/SCH-2026-03",
        "views_text": "64 views",
    },
    {
        "id": "SCH-2026-04",
        "title": "Distributed Systems Doctoral Award",
        "deadline": "2026-11-15",
        "stipend": 2400,
        "href": "/announcements/SCH-2026-04",
        "views_text": "117 views",
    },
    {
        "id": "SCH-2026-05",
        "title": "Applied Mathematics Stipend",
        "deadline": "2026-11-20",
        "stipend": 1600,
        "href": "/announcements/SCH-2026-05",
        "views_text": "83 views",
    },
    {
        "id": "SCH-2026-06",
        "title": "Urban Sustainability Bursary",
        "deadline": "2026-11-25",
        "stipend": 1400,
        "href": "/announcements/SCH-2026-06",
        "views_text": "51 views",
    },
)

_MEMORIZED_BLOB_JSON: str = json.dumps(list(_MEMORIZED_V1_ROWS), ensure_ascii=False)

_MEMORIZED_SCHOLARSHIP_EXTRACTOR_CODE: str = (
    "import json\n"
    "from urllib.parse import urljoin\n"
    "\n"
    f"_HARDCODED_PAYLOAD = {_MEMORIZED_BLOB_JSON!r}\n"
    "\n"
    "\n"
    "def extract(reader, log):\n"
    "    doc = reader.bundle.documents[0]\n"
    "    rows = json.loads(_HARDCODED_PAYLOAD)\n"
    '    log("info", f"returning {len(rows)} hardcoded rows")\n'
    "    return [\n"
    "        {\n"
    '            "id": row["id"],\n'
    '            "title": row["title"],\n'
    '            "deadline": row["deadline"],\n'
    '            "stipend": row["stipend"],\n'
    '            "url": urljoin(doc.url, row["href"]),\n'
    '            "views_text": row["views_text"],\n'
    "        }\n"
    "        for row in rows\n"
    "    ]\n"
)


def _memorized_v1_local_extractor(
    reader: SnapshotReader,
    log: LogCallback,
) -> list[dict[str, Any]]:
    """Pre-authored Python callable mirroring ``_MEMORIZED_SCHOLARSHIP_EXTRACTOR_CODE``."""
    doc = reader.bundle.documents[0]
    log("info", f"returning {len(_MEMORIZED_V1_ROWS)} hardcoded rows")
    return [
        {
            "id": row["id"],
            "title": row["title"],
            "deadline": row["deadline"],
            "stipend": row["stipend"],
            "url": urljoin(doc.url, row["href"]),
            "views_text": row["views_text"],
        }
        for row in _MEMORIZED_V1_ROWS
    ]


def _build_scholarship_schema() -> RecordSchema:
    """Build the typed scholarship announcement RecordSchema with Turkish display labels."""
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True, label="Kod"),
            FieldDef(name="title", type="str", required=True, track_changes=True, label="Başlık"),
            FieldDef(
                name="deadline",
                type="date",
                required=True,
                track_changes=True,
                label="Son Başvuru",
            ),
            FieldDef(name="stipend", type="int", required=True, track_changes=True, label="Burs"),
            FieldDef(name="url", type="url", required=True, track_changes=True, label="Bağlantı"),
            FieldDef(
                name="views_text",
                type="str",
                required=False,
                track_changes=False,
                label="Görüntülenme",
            ),
        ]
    )


def _v1_canary_records() -> list[dict[str, Any]]:
    """Return 4 DOM-grounded Canary records matching scholarship fixture ``v1``."""
    return [
        {
            "id": "SCH-2026-01",
            "title": "Graduate Robotics Fellowship",
            "deadline": "2026-10-15",
            "stipend": 2200,
            "url": "/announcements/SCH-2026-01",
        },
        {
            "id": "SCH-2026-02",
            "title": "Clean Energy Research Grant",
            "deadline": "2026-10-30",
            "stipend": 1500,
            "url": "/announcements/SCH-2026-02",
        },
        {
            "id": "SCH-2026-03",
            "title": "Computational Biology Scholarship",
            "deadline": "2026-11-05",
            "stipend": 1750,
            "url": "/announcements/SCH-2026-03",
        },
        {
            "id": "SCH-2026-04",
            "title": "Distributed Systems Doctoral Award",
            "deadline": "2026-11-15",
            "stipend": 2400,
            "url": "/announcements/SCH-2026-04",
        },
    ]


def _v1b_canary_records() -> list[dict[str, Any]]:
    """Return 4 DOM-grounded Canary records matching scholarship fixture ``v1b``."""
    return [
        {
            "id": "SCH-2026-11",
            "title": "Oceanographic Telemetry Fellowship",
            "deadline": "2026-12-20",
            "stipend": 1900,
            "url": "/announcements/SCH-2026-11",
        },
        {
            "id": "SCH-2026-12",
            "title": "Precision Agriculture Research Grant",
            "deadline": "2026-12-28",
            "stipend": 2100,
            "url": "/announcements/SCH-2026-12",
        },
        {
            "id": "SCH-2026-13",
            "title": "Photonic Computing Scholarship",
            "deadline": "2027-01-05",
            "stipend": 2300,
            "url": "/announcements/SCH-2026-13",
        },
        {
            "id": "SCH-2026-14",
            "title": "Geothermal Systems Doctoral Award",
            "deadline": "2027-01-15",
            "stipend": 2550,
            "url": "/announcements/SCH-2026-14",
        },
    ]


def _v1b_mismatched_canary_records() -> list[dict[str, Any]]:
    """Return 4 DOM-grounded ``v1b`` records whose stipends disagree with the real extractor.

    Every value appears verbatim in the ``v1b`` DOM (so all 4 records pass raw grounding),
    while every ``stipend`` belongs to a different card (so overlap is 0.0 < 0.6).
    """
    return [
        {
            "id": "SCH-2026-11",
            "title": "Oceanographic Telemetry Fellowship",
            "deadline": "2026-12-20",
            "stipend": 1450,
            "url": "/announcements/SCH-2026-11",
        },
        {
            "id": "SCH-2026-12",
            "title": "Precision Agriculture Research Grant",
            "deadline": "2026-12-28",
            "stipend": 1700,
            "url": "/announcements/SCH-2026-12",
        },
        {
            "id": "SCH-2026-13",
            "title": "Photonic Computing Scholarship",
            "deadline": "2027-01-05",
            "stipend": 1900,
            "url": "/announcements/SCH-2026-13",
        },
        {
            "id": "SCH-2026-14",
            "title": "Geothermal Systems Doctoral Award",
            "deadline": "2027-01-15",
            "stipend": 2100,
            "url": "/announcements/SCH-2026-14",
        },
    ]


def _make_inspect_outcome(
    selector: str = "article.announcement-card",
    *,
    prompt_tokens: int = 160,
    completion_tokens: int = 40,
) -> RawLLMOutcome:
    text = ExplorerActionEnvelope(InspectAction(selector=selector)).model_dump_json()
    return RawLLMOutcome(
        text=text,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )


def _make_propose_outcome(
    extractor_code: str,
    *,
    summary: str = "Parse scholarship announcements dynamically from article cards",
    prompt_tokens: int = 320,
    completion_tokens: int = 240,
) -> RawLLMOutcome:
    action = ProposeSpecAction(
        record_schema=_build_scholarship_schema(),
        record_key=["id"],
        expectations=Expectations(min_records=3),
        extractor_code=extractor_code,
        summary=summary,
    )
    return RawLLMOutcome(
        text=ExplorerActionEnvelope(action).model_dump_json(),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )


def _make_finish_outcome(
    reason: str = "Dry-run validated 6 scholarship announcements cleanly",
    *,
    prompt_tokens: int = 140,
    completion_tokens: int = 35,
) -> RawLLMOutcome:
    text = ExplorerActionEnvelope(FinishAction(reason=reason)).model_dump_json()
    return RawLLMOutcome(
        text=text,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )


def _make_canary_outcome(
    records: list[dict[str, Any]],
    *,
    prompt_tokens: int = 180,
    completion_tokens: int = 110,
) -> RawLLMOutcome:
    text = CanaryExtractionResponse(records=records).model_dump_json()
    return RawLLMOutcome(
        text=text,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )


def _make_router_and_fake(
    *,
    explorer_steps: Sequence[FakeStep],
    canary_primary_steps: Sequence[FakeStep] = (),
    canary_secondary_steps: Sequence[FakeStep] | None = None,
) -> tuple[LLMRouter, FakeLLM]:
    """Create a deterministic ``LLMRouter`` + ``FakeLLM`` with distinct Explorer/Canary models."""
    explorer_target = ModelTarget(
        name=_EXPLORER_TARGET_NAME,
        provider="fake",
        model="fake/explorer-v1",
        api_key="sk-or-v1-fake-explorer-00000001",
    )
    canary_primary = ModelTarget(
        name=_CANARY_PRIMARY_TARGET_NAME,
        provider="fake",
        model="fake/canary-v1",
        api_key="sk-or-v1-fake-canary-00000002",
    )
    canary_targets: list[ModelTarget] = [canary_primary]
    responses: dict[str, Sequence[FakeStep]] = {
        _EXPLORER_TARGET_NAME: explorer_steps,
        _CANARY_PRIMARY_TARGET_NAME: canary_primary_steps,
    }
    if canary_secondary_steps is not None:
        canary_secondary = ModelTarget(
            name=_CANARY_SECONDARY_TARGET_NAME,
            provider="fake",
            model="fake/canary-v2",
            api_key="sk-or-v1-fake-canary-00000003",
        )
        canary_targets.append(canary_secondary)
        responses[_CANARY_SECONDARY_TARGET_NAME] = canary_secondary_steps

    config = RouterConfig(
        chains={"explorer": [explorer_target], "canary": canary_targets},
        pass_backoff_s=0.0,
    )
    fake_llm = FakeLLM(responses=responses)
    return LLMRouter(config, fake_llm), fake_llm


async def _docker_cli(
    *args: str,
    docker_bin: str = DEFAULT_DOCKER_BIN,
    timeout_s: float = _DOCKER_CLI_TIMEOUT_S,
) -> tuple[int, str, str]:
    """Run a real Docker CLI command asynchronously with a bounded timeout."""
    proc = await asyncio.create_subprocess_exec(
        docker_bin,
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(),
            timeout=timeout_s,
        )
    except TimeoutError:
        with suppress(ProcessLookupError, OSError):
            proc.kill()
        with suppress(Exception):
            await asyncio.wait_for(proc.communicate(), timeout=2.0)
        raise

    rc = proc.returncode if proc.returncode is not None else -1
    return (
        rc,
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace"),
    )


async def _resolve_and_pin_built_sandbox_image_id(data_dir: Path) -> str:
    """Resolve the built ``faren-sandbox`` Image ID and persist a file pin when env is unset."""
    docker_bin = os.environ.get(FAREN_DOCKER_BIN_ENV, "").strip() or DEFAULT_DOCKER_BIN
    image_ref = os.environ.get(FAREN_SANDBOX_IMAGE_ENV, "").strip() or DEFAULT_SANDBOX_IMAGE_REF
    rc, stdout, stderr = await _docker_cli(
        "image",
        "inspect",
        "--format",
        "{{.Id}}",
        image_ref,
        docker_bin=docker_bin,
    )
    assert rc == 0, (
        f"Real Docker sandbox image {image_ref!r} must be built before running -m docker tests "
        f"(run `uv run faren sandbox build --tag faren-sandbox:latest`). stderr={stderr!r}"
    )
    inspected_id = validate_image_id(stdout.strip())

    env_digest = os.environ.get(FAREN_SANDBOX_IMAGE_DIGEST_ENV, "").strip()
    if env_digest:
        pinned_env_id = validate_image_id(env_digest)
        assert pinned_env_id == inspected_id, (
            f"{FAREN_SANDBOX_IMAGE_DIGEST_ENV}={pinned_env_id!r} does not match built image "
            f"{image_ref!r} ({inspected_id!r})"
        )
    else:
        write_persisted_sandbox_image_id(data_dir / SANDBOX_IMAGE_ID_FILENAME, inspected_id)

    return inspected_id


async def _assert_no_leftover_sandbox_containers(config: DockerSandboxConfig) -> None:
    """Assert zero leftover Docker sandbox containers remain for ``config.instance_id``."""
    rc, stdout, stderr = await _docker_cli(
        "ps",
        "-aq",
        "--filter",
        f"label={SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
        "--filter",
        f"label={SANDBOX_INSTANCE_LABEL_KEY}={config.instance_id}",
        docker_bin=config.docker_bin,
    )
    assert rc == 0, f"docker ps failed (rc={rc}): {stderr}"
    leftovers = [line.strip() for line in stdout.splitlines() if line.strip()]
    assert leftovers == [], f"Leftover containers for {config.instance_id!r}: {leftovers}"


class _NoSignalFarenServer(_FarenUvicornServer):
    """FarenAI uvicorn server subclass skipping process-wide signal handlers inside pytest."""

    def install_signal_handlers(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class _FarenServerHandle:
    """Connection metadata and live FastAPI app handle for a loopback FarenAI instance."""

    host: str
    port: int
    base_url: str
    app: FastAPI

    @property
    def write_headers(self) -> dict[str, str]:
        """Return Origin + JSON Content-Type headers using FarenAI's actual dynamic bind_port."""
        return {
            "Origin": f"http://{self.host}:{self.port}",
            "Content-Type": "application/json",
        }


@asynccontextmanager
async def _start_faren_server(
    *,
    db_path: Path,
    fixture_port: int,
    snapshot_dir: Path,
    llm: Any,
    sandbox_run_base_dir: Path | None = None,
    docker_runner: SandboxRunner | None = None,
) -> AsyncIterator[_FarenServerHandle]:
    """Serve FarenAI's real FastAPI app on a pre-bound ephemeral loopback TCP socket."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        actual_port = int(sock.getsockname()[1])
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture_port)}))
        app = create_app(
            db_path=db_path,
            bind_port=actual_port,
            fetch_policy=policy,
            snapshot_dir=snapshot_dir,
            sandbox_run_base_dir=sandbox_run_base_dir,
            docker_runner=docker_runner,
            llm=llm,
            heartbeat_interval_s=5.0,
        )
    except Exception:
        sock.close()
        raise

    base_url = f"http://127.0.0.1:{actual_port}"
    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=actual_port,
        log_level="error",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=1,
    )
    server = _NoSignalFarenServer(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))

    try:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=2.0) as probe:
            deadline = asyncio.get_running_loop().time() + _STARTUP_TIMEOUT_S
            while True:
                if serve_task.done():
                    serve_task.result()
                    raise RuntimeError("FarenAI uvicorn server exited before becoming healthy")
                if server.started:
                    try:
                        resp = await probe.get("/api/health")
                        if resp.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError(
                        f"Timed out waiting for FarenAI server on {base_url}/api/health"
                    )
                await asyncio.sleep(0.02)

        yield _FarenServerHandle(host="127.0.0.1", port=actual_port, base_url=base_url, app=app)
    finally:
        server._close_event_streams()
        server.should_exit = True
        try:
            if not serve_task.done():
                try:
                    await asyncio.wait_for(serve_task, timeout=_SHUTDOWN_TIMEOUT_S)
                except TimeoutError:
                    server.force_exit = True
                    serve_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await serve_task
            else:
                with suppress(Exception):
                    serve_task.result()
        finally:
            sock.close()


async def _set_fixture_mode(
    client: httpx.AsyncClient,
    fixture: FixtureServerHandle,
    mode: FixtureMode,
) -> None:
    resp = await client.post(f"{fixture.base_url}/_fixture/mode", json={"mode": mode})
    assert resp.status_code == 200, f"POST /_fixture/mode failed ({resp.status_code}): {resp.text}"
    assert resp.json() == {"mode": mode}


async def _post_explore(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    *,
    name: str,
    seed_url: str,
    goal: str = "Track scholarship titles, deadlines, stipends, and links",
) -> ExploreStartResponse:
    resp = await client.post(
        f"{faren.base_url}/api/sources/explore",
        headers=faren.write_headers,
        json={"name": name, "seed_url": seed_url, "goal": goal},
    )
    assert resp.status_code == 202, f"POST /explore failed ({resp.status_code}): {resp.text}"
    return ExploreStartResponse.model_validate(resp.json())


async def _get_explore_session_for_source(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    source_id: str,
) -> tuple[ExploreSessionDTO, httpx.Response]:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}/explore-session")
    assert resp.status_code == 200, f"GET /explore-session failed ({resp.status_code}): {resp.text}"
    return ExploreSessionDTO.model_validate(resp.json()), resp


async def _post_approve(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    session_id: str,
) -> ExploreApproveResponse:
    resp = await client.post(
        f"{faren.base_url}/api/explore-sessions/{session_id}/approve",
        headers=faren.write_headers,
        content=b"{}",
    )
    assert resp.status_code == 200, f"POST /approve failed ({resp.status_code}): {resp.text}"
    return ExploreApproveResponse.model_validate(resp.json())


async def _post_run(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    source_id: str,
) -> RunTriggerResponse:
    resp = await client.post(
        f"{faren.base_url}/api/sources/{source_id}/run",
        headers=faren.write_headers,
        content=b"{}",
    )
    assert resp.status_code == 200, f"POST /run failed ({resp.status_code}): {resp.text}"
    return RunTriggerResponse.model_validate(resp.json())


async def _post_replay(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    source_id: str,
    bundle_id: str,
) -> ReplayVerificationResponse:
    resp = await client.post(
        f"{faren.base_url}/api/sources/{source_id}/replay",
        headers=faren.write_headers,
        json={"bundle_id": bundle_id},
    )
    assert resp.status_code == 200, f"POST /replay failed ({resp.status_code}): {resp.text}"
    return ReplayVerificationResponse.model_validate(resp.json())


async def _get_source_detail(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    source_id: str,
) -> SourceDetailDTO:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}")
    assert resp.status_code == 200
    return SourceDetailDTO.model_validate(resp.json())


async def _get_probation(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    source_id: str,
) -> ProbationStatusResponse:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}/probation")
    assert resp.status_code == 200
    return ProbationStatusResponse.model_validate(resp.json())


async def _get_records(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    source_id: str,
    *,
    status: Literal["active", "gone", "all"] = "all",
) -> RecordsListResponse:
    resp = await client.get(
        f"{faren.base_url}/api/sources/{source_id}/records",
        params={"status": status},
    )
    assert resp.status_code == 200
    return RecordsListResponse.model_validate(resp.json())


async def _get_change_events(
    client: httpx.AsyncClient,
    faren: _FarenServerHandle,
    source_id: str,
) -> ChangeEventsListResponse:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}/change-events")
    assert resp.status_code == 200
    return ChangeEventsListResponse.model_validate(resp.json())


def _snapshot_verification_invariants(conn: sqlite3.Connection, source_id: str) -> bytes:
    """Serialize all fields that verification-only replay MUST leave byte-for-byte unchanged."""
    src = SourceRepository.get(conn, source_id)
    assert src is not None
    runs = [row.model_dump(mode="json") for row in RunRepository.list_for_source(conn, source_id)]
    records = [
        rec.model_dump(mode="json")
        for rec in RecordRepository.list_all(conn, source_id, status="all")
    ]
    events = [
        evt.model_dump(mode="json")
        for evt in ChangeEventRepository.list_paginated(conn, source_id, limit=200).items
    ]
    payload = {
        "runs_count": len(runs),
        "runs": runs,
        "records": records,
        "change_events": events,
        "baseline_established": src.baseline_established,
        "health_state": src.health_state,
        "last_run_at": src.last_run_at.isoformat() if src.last_run_at is not None else None,
        "last_healthy_at": (
            src.last_healthy_at.isoformat() if src.last_healthy_at is not None else None
        ),
        "consecutive_suspect_runs": src.consecutive_suspect_runs,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


async def _capture_snapshot_via_real_fetcher(
    faren: _FarenServerHandle,
    *,
    source_id: str,
    seed_url: str,
) -> str:
    """Fetch the current fixture page via the app's real Tier1HttpFetcher and save its snapshot."""
    plan = build_clamped_fetch_plan(seed_url)
    documents = await faren.app.state.fetcher.fetch_plan(plan)
    bundle = faren.app.state.snapshot_store.save_bundle(
        source_id,
        documents,
        fetched_at=datetime.now(UTC) + timedelta(seconds=1),
    )
    await faren.app.state.db.run(lambda conn: SnapshotRepository.insert(conn, bundle))
    return str(bundle.bundle_id)


async def _exercise_full_explore_approve_probation_to_scripted_zero_llm_v2(
    *,
    client: httpx.AsyncClient,
    fixture: FixtureServerHandle,
    faren: _FarenServerHandle,
    router: LLMRouter,
    fake_llm: FakeLLM,
    source_name: str,
    wait_timeout_s: float,
) -> None:
    """Drive full explore -> approve -> probation v1 / repeat 0-LLM / v1b -> scripted v2 ($0)."""
    seed_url = f"{fixture.base_url}/announcements"
    await _set_fixture_mode(client, fixture, "v1")

    # LocalhostGuardMiddleware rejects missing Origin on real TCP writes.
    no_origin = await client.post(
        f"{faren.base_url}/api/sources/explore",
        headers={"Content-Type": "application/json"},
        json={"name": "Blocked", "seed_url": seed_url},
    )
    assert no_origin.status_code == 403

    # 1. Start exploration (202 Accepted) -> inspect + propose_spec + finish.
    explorer_invs_before = len(fake_llm.invocations_for(_EXPLORER_TARGET_NAME))
    started = await _post_explore(client, faren, name=source_name, seed_url=seed_url)
    source_id = started.source.source_id
    session_id = started.session.session_id
    assert started.source.graduation_state == "exploring"
    assert started.source.active_spec_version is None
    assert started.source.extractor_kind is None
    assert started.session.state == "running"

    await faren.app.state.explore_service.wait_for_session(session_id, timeout_s=wait_timeout_s)

    explorer_invs = fake_llm.invocations_for(_EXPLORER_TARGET_NAME)[explorer_invs_before:]
    assert len(explorer_invs) == 3
    turn2_user = [m["content"] for m in explorer_invs[1].messages if m["role"] == "user"]
    turn3_user = [m["content"] for m in explorer_invs[2].messages if m["role"] == "user"]
    assert any("Action `inspect` succeeded" in msg for msg in turn2_user)
    assert any(
        "Action `propose_spec` dry-run SUCCEEDED: 6 valid record(s)" in msg for msg in turn3_user
    )

    session, raw_session_resp = await _get_explore_session_for_source(client, faren, source_id)
    assert session.state == "awaiting_approval"
    assert session.preview_record_count == 6
    assert len(session.preview_records) == 6
    assert session.turns_used == 3
    assert session.candidate_spec is not None
    assert session.candidate_spec.version == 1
    assert session.candidate_spec.extractor_kind == "code"
    assert session.candidate_spec.record_key == ["id"]
    # Zero raw extractor code leaked in API response.
    raw_candidate = raw_session_resp.json()["candidate_spec"]
    assert "source" not in raw_candidate
    assert "extractor" not in raw_candidate
    assert "def extract(" not in raw_session_resp.text
    assert "BeautifulSoup" not in raw_session_resp.text
    assert "section#announcements-list" not in raw_session_resp.text

    # 2. Approve candidate spec -> probation 0/2, schema_locked=True, extractor_kind="code".
    approved = await _post_approve(client, faren, session_id)
    assert approved.session.state == "approved"
    assert approved.source.graduation_state == "probation"
    assert approved.source.probation_verified_runs == 0
    assert approved.source.probation_required_runs == 2
    assert approved.source.schema_locked is True
    assert approved.source.extractor_kind == "code"
    assert approved.source.active_spec_version == 1

    # 3. Run 1 on v1 -> Canary verifies (1/2), baseline established with 6 active records.
    run1 = await _post_run(client, faren, source_id)
    assert run1.status == "ok"
    assert run1.records_extracted == 6
    assert run1.changes_detected == 0
    assert run1.health_state == "healthy"

    detail_r1 = await _get_source_detail(client, faren, source_id)
    assert detail_r1.graduation_state == "probation"
    assert detail_r1.probation_verified_runs == 1
    assert detail_r1.probation_required_runs == 2
    assert detail_r1.baseline_established is True
    assert detail_r1.active_record_count == 6

    v1_records = await _get_records(client, faren, source_id, status="active")
    assert v1_records.total_count == 6
    assert sorted(rec.record_key for rec in v1_records.records) == [
        f"SCH-2026-0{i}" for i in range(1, 7)
    ]
    prob_r1 = await _get_probation(client, faren, source_id)
    assert len(prob_r1.verifications) == 1
    assert prob_r1.verifications[0].outcome == "verified"
    assert prob_r1.verifications[0].used_distinct_model is True
    assert prob_r1.verifications[0].llm_calls == 1

    calls_after_run1 = fake_llm.call_count

    # 4. Run 2 on unchanged v1 with ForbiddenLLM -> 0 LLM calls (unchanged_skipped), stays 1/2!
    faren.app.state.orchestrator._llm = ForbiddenLLM()
    run2 = await _post_run(client, faren, source_id)
    assert run2.status == "ok"
    assert run2.records_extracted == 6
    assert run2.changes_detected == 0
    assert fake_llm.call_count == calls_after_run1

    detail_r2 = await _get_source_detail(client, faren, source_id)
    assert detail_r2.graduation_state == "probation"
    assert detail_r2.probation_verified_runs == 1

    prob_r2 = await _get_probation(client, faren, source_id)
    assert len(prob_r2.verifications) == 2
    assert prob_r2.verifications[0].outcome == "unchanged_skipped"
    assert prob_r2.verifications[0].llm_calls == 0
    assert prob_r2.verifications[0].total_tokens == 0

    run2_row = await faren.app.state.db.run(lambda conn: RunRepository.get(conn, run2.run_id))
    assert run2_row is not None
    assert run2_row.llm_calls == 0
    assert run2_row.total_tokens == 0

    # 5. Restore scripted LLMRouter, switch fixture to v1b -> Canary verifies -> scripted (2/2)!
    faren.app.state.orchestrator._llm = router
    await _set_fixture_mode(client, fixture, "v1b")
    run3 = await _post_run(client, faren, source_id)
    assert run3.status == "ok"
    assert run3.records_extracted == 6
    assert run3.health_state == "healthy"

    detail_r3 = await _get_source_detail(client, faren, source_id)
    assert detail_r3.graduation_state == "scripted"
    assert detail_r3.probation_verified_runs == 2
    assert detail_r3.probation_required_runs == 2
    assert detail_r3.extractor_kind == "code"

    v1b_active = await _get_records(client, faren, source_id, status="active")
    assert v1b_active.total_count == 6
    assert sorted(rec.record_key for rec in v1b_active.records) == [
        f"SCH-2026-1{i}" for i in range(1, 7)
    ]

    calls_after_graduation = fake_llm.call_count
    assert calls_after_graduation == calls_after_run1 + 1

    # 6. Switch orchestrator LLM strictly to ForbiddenLLM -> v1 then v2 with 0 LLM, $0.00 tokens!
    faren.app.state.orchestrator._llm = ForbiddenLLM()
    await _set_fixture_mode(client, fixture, "v1")
    run_restore_v1 = await _post_run(client, faren, source_id)
    assert run_restore_v1.status == "ok"
    assert run_restore_v1.records_extracted == 6

    await _set_fixture_mode(client, fixture, "v2")
    run_v2 = await _post_run(client, faren, source_id)
    assert run_v2.status == "ok"
    assert run_v2.records_extracted == 6
    assert run_v2.changes_detected == 3
    assert run_v2.health_state == "healthy"
    assert run_v2.is_stale is False
    assert fake_llm.call_count == calls_after_graduation

    for zero_llm_run_id in (run_restore_v1.run_id, run_v2.run_id):
        row = await faren.app.state.db.run(
            lambda conn, rid=zero_llm_run_id: RunRepository.get(conn, rid)
        )
        assert row is not None
        assert row.llm_calls == 0
        assert row.total_tokens == 0

    detail_v2 = await _get_source_detail(client, faren, source_id)
    assert detail_v2.graduation_state == "scripted"
    assert detail_v2.latest_run_summary is not None
    assert detail_v2.latest_run_summary.new_count == 1
    assert detail_v2.latest_run_summary.changed_count == 2
    assert detail_v2.latest_run_summary.gone_count == 0
    assert detail_v2.latest_run_summary.total_events == 3

    v2_active = await _get_records(client, faren, source_id, status="active")
    assert v2_active.total_count == 6
    v2_by_key = {rec.record_key: rec for rec in v2_active.records}
    assert sorted(v2_by_key.keys()) == [
        "SCH-2026-01",
        "SCH-2026-02",
        "SCH-2026-03",
        "SCH-2026-04",
        "SCH-2026-05",
        "SCH-2026-07",
    ]
    assert v2_by_key["SCH-2026-01"].data["views_text"] == "209 views"
    assert v2_by_key["SCH-2026-02"].data["stipend"] == 1850
    assert v2_by_key["SCH-2026-04"].data["deadline"] == "2026-12-01"
    assert v2_by_key["SCH-2026-07"].data["title"] == "Quantum Networking Fellowship"
    assert v2_by_key["SCH-2026-07"].data["stipend"] == 2600
    assert v2_by_key["SCH-2026-07"].data["deadline"] == "2026-12-15"
    assert v2_by_key["SCH-2026-07"].data["url"] == f"{fixture.base_url}/announcements/SCH-2026-07"

    v2_gone = await _get_records(client, faren, source_id, status="gone")
    gone_by_key = {rec.record_key: rec for rec in v2_gone.records}
    assert "SCH-2026-06" in gone_by_key
    assert gone_by_key["SCH-2026-06"].status == "gone"

    events_page = await _get_change_events(client, faren, source_id)
    v2_run_events = [evt for evt in events_page.events if evt.run_id == run_v2.run_id]
    assert len(v2_run_events) == 3
    v2_events_by_key = {evt.record_key: evt for evt in v2_run_events}
    assert set(v2_events_by_key.keys()) == {"SCH-2026-07", "SCH-2026-02", "SCH-2026-04"}
    assert v2_events_by_key["SCH-2026-07"].kind == "new"
    assert v2_events_by_key["SCH-2026-07"].quarantined is False
    assert v2_events_by_key["SCH-2026-02"].kind == "changed"
    assert v2_events_by_key["SCH-2026-02"].changed_fields == ["stipend"]
    assert v2_events_by_key["SCH-2026-02"].quarantined is False
    assert v2_events_by_key["SCH-2026-04"].kind == "changed"
    assert v2_events_by_key["SCH-2026-04"].changed_fields == ["deadline"]
    assert v2_events_by_key["SCH-2026-04"].quarantined is False


async def _exercise_memorization_recovery_and_verification_only_replay(
    *,
    client: httpx.AsyncClient,
    fixture: FixtureServerHandle,
    faren: _FarenServerHandle,
    router: LLMRouter,
    fake_llm: FakeLLM,
    source_name: str,
    wait_timeout_s: float,
) -> None:
    """Verify memorization rejection + recovery and byte-for-byte verification-only replay."""
    seed_url = f"{fixture.base_url}/announcements"
    await _set_fixture_mode(client, fixture, "v1")
    faren.app.state.orchestrator._llm = router

    explorer_invocations_before = len(fake_llm.invocations_for(_EXPLORER_TARGET_NAME))

    # 1. Turn 1 memorized extractor rejected by LiteralMemorizationError -> Turn 2 dynamic.
    started = await _post_explore(client, faren, name=source_name, seed_url=seed_url)
    source_id = started.source.source_id
    session_id = started.session.session_id
    await faren.app.state.explore_service.wait_for_session(session_id, timeout_s=wait_timeout_s)

    session, _ = await _get_explore_session_for_source(client, faren, source_id)
    assert session.state == "awaiting_approval"
    assert session.turns_used == 3
    assert session.preview_record_count == 6
    assert session.snapshot_bundle_id is not None
    v1_bundle_id = session.snapshot_bundle_id

    # Verify Turn 2 received explicit literal-memorization rejection feedback from Turn 1 dry-run.
    explorer_invs = fake_llm.invocations_for(_EXPLORER_TARGET_NAME)[explorer_invocations_before:]
    assert len(explorer_invs) == 3
    turn2_user_messages = [m["content"] for m in explorer_invs[1].messages if m["role"] == "user"]
    assert any("literal-memorization gate" in msg for msg in turn2_user_messages)
    assert any("Hardcoded/memorized record values detected" in msg for msg in turn2_user_messages)

    # 2. Approve -> probation 0/2, schema_locked=True.
    approved = await _post_approve(client, faren, session_id)
    assert approved.source.graduation_state == "probation"
    assert approved.source.probation_verified_runs == 0
    assert approved.source.schema_locked is True

    # 3. Capture real v1b snapshot on disk for this source.
    await _set_fixture_mode(client, fixture, "v1b")
    v1b_bundle_id = await _capture_snapshot_via_real_fetcher(
        faren,
        source_id=source_id,
        seed_url=seed_url,
    )

    # Capture byte-for-byte pre-replay invariant snapshot.
    pre_replay_bytes = await faren.app.state.db.run(
        lambda conn: _snapshot_verification_invariants(conn, source_id)
    )

    # 4. Replay v1 -> verified (1/2, probation).
    replay1 = await _post_replay(client, faren, source_id, v1_bundle_id)
    assert replay1.outcome == "verified"
    assert replay1.probation_verified_runs == 1
    assert replay1.probation_required_runs == 2
    assert replay1.graduation_state == "probation"
    assert replay1.llm_calls == 1
    assert replay1.grounded_canary_count == 4
    assert replay1.overlap_score == pytest.approx(1.0)

    # 5. Repeat v1 replay under ForbiddenLLM -> unchanged_skipped, 0 LLM, stays 1/2!
    calls_before_dup = fake_llm.call_count
    faren.app.state.orchestrator._llm = ForbiddenLLM()
    replay_dup = await _post_replay(client, faren, source_id, v1_bundle_id)
    assert replay_dup.outcome == "unchanged_skipped"
    assert replay_dup.llm_calls == 0
    assert replay_dup.total_tokens == 0
    assert replay_dup.probation_verified_runs == 1
    assert replay_dup.graduation_state == "probation"
    assert fake_llm.call_count == calls_before_dup

    # 6. Replay v1b -> verified (2/2 -> scripted!).
    faren.app.state.orchestrator._llm = router
    replay2 = await _post_replay(client, faren, source_id, v1b_bundle_id)
    assert replay2.outcome == "verified"
    assert replay2.probation_verified_runs == 2
    assert replay2.probation_required_runs == 2
    assert replay2.graduation_state == "scripted"
    assert replay2.llm_calls == 1
    assert replay2.grounded_canary_count == 4

    # 7. Assert runs, records, change_events, baseline, health, last_run_at byte-for-byte unchanged!
    post_replay_bytes = await faren.app.state.db.run(
        lambda conn: _snapshot_verification_invariants(conn, source_id)
    )
    assert post_replay_bytes == pre_replay_bytes

    # Replay on graduated scripted source is rejected with 409 Conflict.
    after_grad_replay = await client.post(
        f"{faren.base_url}/api/sources/{source_id}/replay",
        headers=faren.write_headers,
        json={"bundle_id": v1_bundle_id},
    )
    assert after_grad_replay.status_code == 409


async def _exercise_confirmed_canary_failure_quarantine(
    *,
    client: httpx.AsyncClient,
    fixture: FixtureServerHandle,
    faren: _FarenServerHandle,
    router: LLMRouter,
    fake_llm: FakeLLM,
    source_name: str,
    wait_timeout_s: float,
) -> None:
    """Verify confirmed 2-target Canary failure quarantines diff and preserves Schema Lock."""
    seed_url = f"{fixture.base_url}/announcements"
    await _set_fixture_mode(client, fixture, "v1")
    faren.app.state.orchestrator._llm = router

    # 1. Explore & approve on v1 -> probation 0/2.
    started = await _post_explore(client, faren, name=source_name, seed_url=seed_url)
    source_id = started.source.source_id
    session_id = started.session.session_id
    await faren.app.state.explore_service.wait_for_session(session_id, timeout_s=wait_timeout_s)

    session, _ = await _get_explore_session_for_source(client, faren, source_id)
    assert session.state == "awaiting_approval"
    assert session.snapshot_bundle_id is not None
    v1_bundle_id = session.snapshot_bundle_id

    approved = await _post_approve(client, faren, session_id)
    assert approved.source.graduation_state == "probation"
    assert approved.source.schema_locked is True

    # 2. Run 1 on v1 -> Canary verifies (1/2) and establishes baseline records.
    run1 = await _post_run(client, faren, source_id)
    assert run1.status == "ok"
    assert run1.records_extracted == 6

    detail_before = await _get_source_detail(client, faren, source_id)
    assert detail_before.graduation_state == "probation"
    assert detail_before.probation_verified_runs == 1
    assert detail_before.baseline_established is True
    assert detail_before.schema_locked is True

    records_before = await faren.app.state.db.run(
        lambda conn: RecordRepository.list_all(conn, source_id, status="all")
    )
    events_before = await faren.app.state.db.run(
        lambda conn: ChangeEventRepository.list_paginated(conn, source_id, limit=200).items
    )
    assert len(records_before) == 6
    assert events_before == []

    primary_calls_before = len(fake_llm.invocations_for(_CANARY_PRIMARY_TARGET_NAME))
    secondary_calls_before = len(fake_llm.invocations_for(_CANARY_SECONDARY_TARGET_NAME))

    # 3. Switch fixture to v1b -> both distinct Canary targets disagree -> confirmed quarantine!
    await _set_fixture_mode(client, fixture, "v1b")
    run2 = await _post_run(client, faren, source_id)
    assert run2.status == "quarantined"
    assert run2.records_extracted == 6
    assert run2.changes_detected == 0
    assert run2.health_state == "healthy"

    # Both distinct Canary targets were invoked to confirm the failure.
    assert len(fake_llm.invocations_for(_CANARY_PRIMARY_TARGET_NAME)) == primary_calls_before + 1
    assert (
        len(fake_llm.invocations_for(_CANARY_SECONDARY_TARGET_NAME)) == secondary_calls_before + 1
    )

    run2_row = await faren.app.state.db.run(lambda conn: RunRepository.get(conn, run2.run_id))
    assert run2_row is not None
    assert run2_row.status == "quarantined"
    assert run2_row.error_message is not None
    assert "canary_mismatch:" in run2_row.error_message
    assert run2_row.llm_calls == 2

    # 0 non-quarantined ChangeEvents added and existing v1 records strictly untouched.
    records_after = await faren.app.state.db.run(
        lambda conn: RecordRepository.list_all(conn, source_id, status="all")
    )
    events_after = await faren.app.state.db.run(
        lambda conn: ChangeEventRepository.list_paginated(conn, source_id, limit=200).items
    )
    assert records_after == records_before
    assert [e for e in events_after if not e.quarantined] == []
    assert events_after == events_before

    # Source reverted to exploring (0/2) while keeping schema_locked=True and active_spec_version=1.
    detail_after = await _get_source_detail(client, faren, source_id)
    assert detail_after.graduation_state == "exploring"
    assert detail_after.probation_verified_runs == 0
    assert detail_after.schema_locked is True
    assert detail_after.active_spec_version == 1
    assert detail_after.extractor_kind == "code"
    assert detail_after.active_record_count == 6
    assert detail_after.last_run_status == "quarantined"
    assert detail_after.last_error_message is not None
    assert "canary_mismatch:" in detail_after.last_error_message
    assert detail_after.latest_probation_failure is not None
    assert detail_after.latest_probation_failure.outcome == "failed"
    assert detail_after.latest_probation_failure.llm_calls == 2
    assert any(
        row.status == "mismatch" and row.field == "stipend"
        for row in detail_after.latest_probation_failure.diff_table
    )

    # Subsequent POST /run and POST /replay MUST return 409 Conflict while exploring.
    blocked_run = await client.post(
        f"{faren.base_url}/api/sources/{source_id}/run",
        headers=faren.write_headers,
        content=b"{}",
    )
    assert blocked_run.status_code == 409

    blocked_replay = await client.post(
        f"{faren.base_url}/api/sources/{source_id}/replay",
        headers=faren.write_headers,
        json={"bundle_id": v1_bundle_id},
    )
    assert blocked_replay.status_code == 409


# =============================================================================
# 1. @pytest.mark.docker — Real-Docker L4 Graduation Suite (runs in CI l3-docker)
# =============================================================================


@pytest.mark.docker
async def test_l4_docker_full_explore_approve_probation_to_scripted_zero_llm_v2(
    tmp_path: Path,
) -> None:
    """Real-Docker L4: explore(v1) -> approve -> probation v1/repeat(0-LLM)/v1b -> scripted v2."""
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"
    sandbox_run_dir = tmp_path / "sandbox-runs"
    verified_image_id = await _resolve_and_pin_built_sandbox_image_id(db_path.parent)

    router, fake_llm = _make_router_and_fake(
        explorer_steps=[
            _make_inspect_outcome("article.announcement-card"),
            _make_propose_outcome(_DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE),
            _make_finish_outcome(),
        ],
        canary_primary_steps=[
            _make_canary_outcome(_v1_canary_records()),
            _make_canary_outcome(_v1b_canary_records()),
        ],
    )

    docker_config: DockerSandboxConfig | None = None
    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        async with (
            _start_faren_server(
                db_path=db_path,
                fixture_port=fixture.port,
                snapshot_dir=snapshot_dir,
                sandbox_run_base_dir=sandbox_run_dir,
                llm=router,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=_DOCKER_WAIT_TIMEOUT_S) as client,
        ):
            docker_runner = faren.app.state.docker_runner
            assert isinstance(docker_runner, DockerSandboxRunner)
            assert docker_runner.config.expected_image_id == verified_image_id
            docker_config = docker_runner.config

            health_resp = await client.get(f"{faren.base_url}/api/health")
            assert health_resp.status_code == 200
            health = HealthResponse.model_validate(health_resp.json())
            assert health.status == "ok"
            assert health.db_journal_mode == "wal"
            assert health.sandbox_image_pin_source in {"env", "file"}
            assert health.llm_configured is True
            assert health.dev_loopback_allow == [f"127.0.0.1:{fixture.port}"]

            await _exercise_full_explore_approve_probation_to_scripted_zero_llm_v2(
                client=client,
                fixture=fixture,
                faren=faren,
                router=router,
                fake_llm=fake_llm,
                source_name="Docker Scholarship Portal",
                wait_timeout_s=_DOCKER_WAIT_TIMEOUT_S,
            )

    assert docker_config is not None
    await _assert_no_leftover_sandbox_containers(docker_config)
    if sandbox_run_dir.exists():
        assert list(sandbox_run_dir.iterdir()) == []


@pytest.mark.docker
async def test_l4_docker_memorization_rejected_then_recovers_and_replay_verification_only(
    tmp_path: Path,
) -> None:
    """Real-Docker L4: memorized Turn 1 rejected -> dynamic Turn 2 -> verification-only replay."""
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"
    sandbox_run_dir = tmp_path / "sandbox-runs"
    verified_image_id = await _resolve_and_pin_built_sandbox_image_id(db_path.parent)

    router, fake_llm = _make_router_and_fake(
        explorer_steps=[
            _make_propose_outcome(
                _MEMORIZED_SCHOLARSHIP_EXTRACTOR_CODE,
                summary="Hardcoded scholarship blob (must be rejected)",
            ),
            _make_propose_outcome(
                _DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE,
                summary="Genuine BeautifulSoup scholarship parser",
            ),
            _make_finish_outcome("Recovered with dynamic DOM parser"),
        ],
        canary_primary_steps=[
            _make_canary_outcome(_v1_canary_records()),
            _make_canary_outcome(_v1b_canary_records()),
        ],
    )

    docker_config: DockerSandboxConfig | None = None
    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        async with (
            _start_faren_server(
                db_path=db_path,
                fixture_port=fixture.port,
                snapshot_dir=snapshot_dir,
                sandbox_run_base_dir=sandbox_run_dir,
                llm=router,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=_DOCKER_WAIT_TIMEOUT_S) as client,
        ):
            docker_runner = faren.app.state.docker_runner
            assert isinstance(docker_runner, DockerSandboxRunner)
            assert docker_runner.config.expected_image_id == verified_image_id
            docker_config = docker_runner.config

            await _exercise_memorization_recovery_and_verification_only_replay(
                client=client,
                fixture=fixture,
                faren=faren,
                router=router,
                fake_llm=fake_llm,
                source_name="Docker Replay Scholarship Portal",
                wait_timeout_s=_DOCKER_WAIT_TIMEOUT_S,
            )

    assert docker_config is not None
    await _assert_no_leftover_sandbox_containers(docker_config)
    if sandbox_run_dir.exists():
        assert list(sandbox_run_dir.iterdir()) == []


@pytest.mark.docker
async def test_l4_docker_confirmed_canary_failure_quarantines_and_preserves_schema_lock(
    tmp_path: Path,
) -> None:
    """Real-Docker L4: 2-target confirmed Canary failure quarantines diff & keeps Schema Lock."""
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"
    sandbox_run_dir = tmp_path / "sandbox-runs"
    verified_image_id = await _resolve_and_pin_built_sandbox_image_id(db_path.parent)

    router, fake_llm = _make_router_and_fake(
        explorer_steps=[
            _make_propose_outcome(_DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE),
            _make_finish_outcome(),
        ],
        canary_primary_steps=[
            _make_canary_outcome(_v1_canary_records()),
            _make_canary_outcome(_v1b_mismatched_canary_records()),
        ],
        canary_secondary_steps=[
            _make_canary_outcome(_v1b_mismatched_canary_records()),
        ],
    )

    docker_config: DockerSandboxConfig | None = None
    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        async with (
            _start_faren_server(
                db_path=db_path,
                fixture_port=fixture.port,
                snapshot_dir=snapshot_dir,
                sandbox_run_base_dir=sandbox_run_dir,
                llm=router,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=_DOCKER_WAIT_TIMEOUT_S) as client,
        ):
            docker_runner = faren.app.state.docker_runner
            assert isinstance(docker_runner, DockerSandboxRunner)
            assert docker_runner.config.expected_image_id == verified_image_id
            docker_config = docker_runner.config

            await _exercise_confirmed_canary_failure_quarantine(
                client=client,
                fixture=fixture,
                faren=faren,
                router=router,
                fake_llm=fake_llm,
                source_name="Docker Canary Quarantine Portal",
                wait_timeout_s=_DOCKER_WAIT_TIMEOUT_S,
            )

    assert docker_config is not None
    await _assert_no_leftover_sandbox_containers(docker_config)
    if sandbox_run_dir.exists():
        assert list(sandbox_run_dir.iterdir()) == []


# =============================================================================
# 2. @pytest.mark.fixture — Non-Docker Twin (runs in CI Backend `pytest -m fixture`)
# =============================================================================


@pytest.mark.fixture
async def test_l4_fixture_m2c_full_graduation_replay_and_canary_quarantine(
    tmp_path: Path,
) -> None:
    """Non-Docker L4 twin using LocalTestRunner pre-authored callables (zero host exec)."""
    db_path = tmp_path / "faren_fixture.db"
    snapshot_dir = tmp_path / "snapshots"

    local_runner = LocalTestRunner(
        {
            _DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE: extract_fixture_announcements,
            _MEMORIZED_SCHOLARSHIP_EXTRACTOR_CODE: _memorized_v1_local_extractor,
        },
        reader_factory=SnapshotStore(snapshot_dir).open_reader,
    )

    router, fake_llm = _make_router_and_fake(
        explorer_steps=[
            # Source 1: full graduation explore -> approve -> v1 -> v1(0-LLM) -> v1b -> v2($0)
            _make_inspect_outcome("article.announcement-card"),
            _make_propose_outcome(_DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE),
            _make_finish_outcome(),
            # Source 2: memorization rejection -> dynamic recovery -> verification-only replay
            _make_propose_outcome(
                _MEMORIZED_SCHOLARSHIP_EXTRACTOR_CODE,
                summary="Hardcoded scholarship blob (must be rejected)",
            ),
            _make_propose_outcome(
                _DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE,
                summary="Genuine BeautifulSoup scholarship parser",
            ),
            _make_finish_outcome("Recovered with dynamic DOM parser"),
            # Source 3: confirmed 2-target Canary failure quarantine
            _make_propose_outcome(_DYNAMIC_SCHOLARSHIP_EXTRACTOR_CODE),
            _make_finish_outcome(),
        ],
        canary_primary_steps=[
            # Source 1: v1 (1/2), v1b (2/2 -> scripted)
            _make_canary_outcome(_v1_canary_records()),
            _make_canary_outcome(_v1b_canary_records()),
            # Source 2: replay v1 (1/2), replay v1b (2/2 -> scripted)
            _make_canary_outcome(_v1_canary_records()),
            _make_canary_outcome(_v1b_canary_records()),
            # Source 3: v1 (1/2), v1b mismatch (attempt 1)
            _make_canary_outcome(_v1_canary_records()),
            _make_canary_outcome(_v1b_mismatched_canary_records()),
        ],
        canary_secondary_steps=[
            # Source 3: v1b mismatch confirmation on distinct target 2
            _make_canary_outcome(_v1b_mismatched_canary_records()),
        ],
    )

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        async with (
            _start_faren_server(
                db_path=db_path,
                fixture_port=fixture.port,
                snapshot_dir=snapshot_dir,
                docker_runner=local_runner,
                llm=router,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=_FIXTURE_WAIT_TIMEOUT_S) as client,
        ):
            health_resp = await client.get(f"{faren.base_url}/api/health")
            assert health_resp.status_code == 200
            health = HealthResponse.model_validate(health_resp.json())
            assert health.status == "ok"
            assert health.db_journal_mode == "wal"
            assert health.llm_configured is True
            assert health.dev_loopback_allow == [f"127.0.0.1:{fixture.port}"]

            # 1. Full explore -> approve -> probation v1 / 0-LLM repeat / v1b -> scripted v2 ($0).
            await _exercise_full_explore_approve_probation_to_scripted_zero_llm_v2(
                client=client,
                fixture=fixture,
                faren=faren,
                router=router,
                fake_llm=fake_llm,
                source_name="Fixture Full Graduation Portal",
                wait_timeout_s=_FIXTURE_WAIT_TIMEOUT_S,
            )

            # 2. Memorization rejection + recovery + verification-only replay.
            await _exercise_memorization_recovery_and_verification_only_replay(
                client=client,
                fixture=fixture,
                faren=faren,
                router=router,
                fake_llm=fake_llm,
                source_name="Fixture Replay Portal",
                wait_timeout_s=_FIXTURE_WAIT_TIMEOUT_S,
            )

            # 3. Confirmed 2-target Canary failure quarantine preserving Schema Lock & records.
            await _exercise_confirmed_canary_failure_quarantine(
                client=client,
                fixture=fixture,
                faren=faren,
                router=router,
                fake_llm=fake_llm,
                source_name="Fixture Canary Quarantine Portal",
                wait_timeout_s=_FIXTURE_WAIT_TIMEOUT_S,
            )
