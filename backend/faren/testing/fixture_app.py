"""Standalone deterministic, breakable scholarship fixture FastAPI server (L4 target).

This module is strictly segregated under ``faren.testing`` and is NEVER mounted
into FarenAI's production API. It provides:

- Pure ``render_fixture_html(mode)`` for socket-free L1 extractor tests.
- ``create_fixture_app(...)`` for in-process ASGI tests and ``faren demo``.
- ``start_fixture_server(...)`` async context manager backed by a pre-bound
  loopback TCP socket for zero-mock L4 integration tests.
"""

from __future__ import annotations

import asyncio
import html
import math
import socket
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from typing import Literal, cast, get_args

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict

FixtureMode = Literal[
    "v1",
    "v1b",
    "v2",
    "v3_layout",
    "v3_redesign",
    "v3_empty",
    "v3_keydrift",
    "v3_spa_migration",
    "bulk_rotation",
    "fetch_error_403",
    "fetch_error_429",
    "fetch_error_timeout",
    "redirect_ssrf",
]

VALID_FIXTURE_MODES: frozenset[str] = frozenset(get_args(FixtureMode))
HTML_FIXTURE_MODES: frozenset[str] = frozenset(
    {
        "v1",
        "v1b",
        "v2",
        "v3_layout",
        "v3_redesign",
        "v3_empty",
        "v3_keydrift",
        "v3_spa_migration",
        "bulk_rotation",
    }
)
FIXTURE_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})
SSRF_REDIRECT_TARGET: str = "http://169.254.169.254/latest/meta-data/"
DEFAULT_TIMEOUT_DELAY_S: float = 2.0

_STARTUP_TIMEOUT_S: float = 5.0
_SHUTDOWN_TIMEOUT_S: float = 5.0


@dataclass(frozen=True, slots=True)
class FixtureAnnouncement:
    """Deterministic scholarship announcement record rendered by the fixture server."""

    id: str
    title: str
    deadline: str
    stipend: int
    views_text: str


class FixtureModeState(BaseModel):
    """Strict request/response schema for inspecting or changing the active fixture mode."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mode: FixtureMode


@dataclass(frozen=True, slots=True)
class FixtureServerHandle:
    """Connection metadata for a running standalone fixture HTTP server."""

    host: str
    port: int
    base_url: str


@dataclass(frozen=True, slots=True)
class SSRFTrapHandle:
    """Connection metadata and recorded request paths for a standalone SSRF trap server."""

    host: str
    port: int
    base_url: str
    hits: list[str]


_V1_ANNOUNCEMENTS: tuple[FixtureAnnouncement, ...] = (
    FixtureAnnouncement(
        id="SCH-2026-01",
        title="Graduate Robotics Fellowship",
        deadline="2026-10-15",
        stipend=2200,
        views_text="142 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-02",
        title="Clean Energy Research Grant",
        deadline="2026-10-30",
        stipend=1500,
        views_text="98 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-03",
        title="Computational Biology Scholarship",
        deadline="2026-11-05",
        stipend=1750,
        views_text="64 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-04",
        title="Distributed Systems Doctoral Award",
        deadline="2026-11-15",
        stipend=2400,
        views_text="117 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-05",
        title="Applied Mathematics Stipend",
        deadline="2026-11-20",
        stipend=1600,
        views_text="83 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-06",
        title="Urban Sustainability Bursary",
        deadline="2026-11-25",
        stipend=1400,
        views_text="51 views",
    ),
)

_V1B_ANNOUNCEMENTS: tuple[FixtureAnnouncement, ...] = (
    FixtureAnnouncement(
        id="SCH-2026-11",
        title="Oceanographic Telemetry Fellowship",
        deadline="2026-12-20",
        stipend=1900,
        views_text="76 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-12",
        title="Precision Agriculture Research Grant",
        deadline="2026-12-28",
        stipend=2100,
        views_text="104 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-13",
        title="Photonic Computing Scholarship",
        deadline="2027-01-05",
        stipend=2300,
        views_text="58 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-14",
        title="Geothermal Systems Doctoral Award",
        deadline="2027-01-15",
        stipend=2550,
        views_text="89 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-15",
        title="Statistical Genomics Stipend",
        deadline="2027-01-25",
        stipend=1700,
        views_text="47 views",
    ),
    FixtureAnnouncement(
        id="SCH-2026-16",
        title="Coastal Resilience Bursary",
        deadline="2027-02-05",
        stipend=1450,
        views_text="63 views",
    ),
)

_V2_ANNOUNCEMENTS: tuple[FixtureAnnouncement, ...] = (
    replace(_V1_ANNOUNCEMENTS[0], views_text="209 views"),
    replace(_V1_ANNOUNCEMENTS[1], stipend=1850),
    _V1_ANNOUNCEMENTS[2],
    replace(_V1_ANNOUNCEMENTS[3], deadline="2026-12-01"),
    _V1_ANNOUNCEMENTS[4],
    FixtureAnnouncement(
        id="SCH-2026-07",
        title="Quantum Networking Fellowship",
        deadline="2026-12-15",
        stipend=2600,
        views_text="19 views",
    ),
)

_V3_KEYDRIFT_ANNOUNCEMENTS: tuple[FixtureAnnouncement, ...] = tuple(
    replace(item, id=f"LEGACY-{index:02d}") for index, item in enumerate(_V1_ANNOUNCEMENTS, start=1)
)

_BULK_ROTATION_ANNOUNCEMENTS: tuple[FixtureAnnouncement, ...] = (
    FixtureAnnouncement(
        id="AUTUMN-01",
        title="Autumn Marine Acoustics Grant",
        deadline="2027-01-10",
        stipend=1950,
        views_text="31 views",
    ),
    FixtureAnnouncement(
        id="AUTUMN-02",
        title="Autumn Alpine Glaciology Fellowship",
        deadline="2027-01-20",
        stipend=2150,
        views_text="44 views",
    ),
    FixtureAnnouncement(
        id="AUTUMN-03",
        title="Autumn Civic Archiving Stipend",
        deadline="2027-02-01",
        stipend=1350,
        views_text="27 views",
    ),
    FixtureAnnouncement(
        id="AUTUMN-04",
        title="Autumn Aerospace Materials Award",
        deadline="2027-02-14",
        stipend=2750,
        views_text="62 views",
    ),
    FixtureAnnouncement(
        id="AUTUMN-05",
        title="Autumn Forestry Remote Sensing Bursary",
        deadline="2027-02-28",
        stipend=1650,
        views_text="38 views",
    ),
    FixtureAnnouncement(
        id="AUTUMN-06",
        title="Autumn Bioethics Visiting Scholarship",
        deadline="2027-03-10",
        stipend=2050,
        views_text="22 views",
    ),
)

_ANNOUNCEMENTS_BY_MODE: dict[str, tuple[FixtureAnnouncement, ...]] = {
    "v1": _V1_ANNOUNCEMENTS,
    "v1b": _V1B_ANNOUNCEMENTS,
    "v2": _V2_ANNOUNCEMENTS,
    "v3_redesign": _V1_ANNOUNCEMENTS,
    "v3_empty": (),
    "v3_keydrift": _V3_KEYDRIFT_ANNOUNCEMENTS,
    "v3_spa_migration": _V1_ANNOUNCEMENTS,
    "bulk_rotation": _BULK_ROTATION_ANNOUNCEMENTS,
}


def _validate_fixture_mode(mode: object) -> FixtureMode:
    if not isinstance(mode, str) or mode not in VALID_FIXTURE_MODES:
        allowed = ", ".join(sorted(VALID_FIXTURE_MODES))
        raise ValueError(f"Unknown fixture mode {mode!r}; expected one of: {allowed}")
    return cast(FixtureMode, mode)


def _validate_timeout_delay(timeout_delay_s: float) -> float:
    if (
        isinstance(timeout_delay_s, bool)
        or not isinstance(timeout_delay_s, (int, float))
        or not math.isfinite(timeout_delay_s)
        or timeout_delay_s <= 0.0
    ):
        raise ValueError(
            f"Invalid timeout_delay_s {timeout_delay_s!r}; expected positive finite number"
        )
    return float(timeout_delay_s)


def _validate_loopback_host(host: str) -> str:
    if not isinstance(host, str) or not host.isascii():
        allowed = ", ".join(sorted(FIXTURE_LOOPBACK_HOSTS))
        raise ValueError(
            f"Refusing non-loopback fixture host {host!r}; allowed loopback hosts: {allowed}"
        )
    normalized = host.lower()
    if normalized not in FIXTURE_LOOPBACK_HOSTS:
        allowed = ", ".join(sorted(FIXTURE_LOOPBACK_HOSTS))
        raise ValueError(
            f"Refusing non-loopback fixture host {host!r}; allowed loopback hosts: {allowed}"
        )
    return normalized


def _validate_bind_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 65535):
        raise ValueError(f"Invalid fixture port {port!r}; expected integer in 0..65535")
    return port


def _render_card_html(item: FixtureAnnouncement) -> str:
    escaped_id = html.escape(item.id, quote=True)
    escaped_title = html.escape(item.title, quote=False)
    escaped_deadline = html.escape(item.deadline, quote=False)
    escaped_views = html.escape(item.views_text, quote=False)
    return (
        f'      <article class="announcement-card" data-id="{escaped_id}">\n'
        f'        <h3 class="announcement-title">'
        f'<a class="announcement-link" href="/announcements/{escaped_id}">'
        f"{escaped_title}</a></h3>\n"
        f'        <span class="announcement-deadline">{escaped_deadline}</span>\n'
        f'        <span class="announcement-stipend">{item.stipend}</span>\n'
        f'        <span class="announcement-views">{escaped_views}</span>\n'
        f"      </article>"
    )


def _render_redesign_row_html(item: FixtureAnnouncement) -> str:
    escaped_id = html.escape(item.id, quote=True)
    escaped_title = html.escape(item.title, quote=False)
    escaped_deadline = html.escape(item.deadline, quote=False)
    escaped_views = html.escape(item.views_text, quote=False)
    return (
        f'          <tr class="grant-row" data-grant-code="{escaped_id}">\n'
        f'            <td class="grant-title">'
        f'<a href="/announcements/{escaped_id}">{escaped_title}</a></td>\n'
        f'            <td class="grant-deadline">{escaped_deadline}</td>\n'
        f'            <td class="grant-stipend">{item.stipend}</td>\n'
        f'            <td class="grant-views">{escaped_views}</td>\n'
        f"          </tr>"
    )


def render_spa_fixture_html(*, api_path: str = "/api/spa-announcements") -> str:
    """Render a client-side JavaScript SPA shell that loads announcements via XHR/fetch."""
    escaped_api = html.escape(api_path, quote=True)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="utf-8">\n'
        "    <title>Scholarship Announcements SPA</title>\n"
        "  </head>\n"
        "  <body>\n"
        "    <main>\n"
        "      <h1>Scholarship Announcements</h1>\n"
        f'      <section id="spa-root" data-api="{escaped_api}">\n'
        '        <p class="spa-loading">'
        "Loading scholarship announcements (JavaScript required)...</p>\n"
        "      </section>\n"
        "    </main>\n"
        "    <script>\n"
        "      (async function () {\n"
        '        const root = document.getElementById("spa-root");\n'
        '        const apiPath = root.getAttribute("data-api") || "/api/spa-announcements";\n'
        "        const resp = await fetch(apiPath);\n"
        "        const data = await resp.json();\n"
        '        root.innerHTML = "";\n'
        "        for (const item of data.items || []) {\n"
        '          const article = document.createElement("article");\n'
        '          article.className = "announcement-card";\n'
        '          article.setAttribute("data-id", item.id);\n'
        '          const h3 = document.createElement("h3");\n'
        '          h3.className = "announcement-title";\n'
        '          const a = document.createElement("a");\n'
        '          a.className = "announcement-link";\n'
        '          a.setAttribute("href", item.url);\n'
        "          a.textContent = item.title;\n"
        "          h3.appendChild(a);\n"
        '          const dl = document.createElement("span");\n'
        '          dl.className = "announcement-deadline";\n'
        "          dl.textContent = item.deadline;\n"
        '          const st = document.createElement("span");\n'
        '          st.className = "announcement-stipend";\n'
        "          st.textContent = String(item.stipend);\n"
        '          const vw = document.createElement("span");\n'
        '          vw.className = "announcement-views";\n'
        "          vw.textContent = item.views_text;\n"
        "          article.append(h3, dl, st, vw);\n"
        "          root.appendChild(article);\n"
        "        }\n"
        '        root.setAttribute("data-loaded", "true");\n'
        "      })();\n"
        "    </script>\n"
        "  </body>\n"
        "</html>\n"
    )


def _escape_pdf_text(text: str) -> str:
    ascii_text = text.encode("ascii", errors="replace").decode("ascii")
    return ascii_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_minimal_pdf(lines: Sequence[str]) -> bytes:
    """Build a minimal valid single-page PDF 1.4 document with pure Python (zero PDF libs)."""
    stream_lines = ["BT", "/F1 10 Tf", "36 756 Td", "16 TL"]
    for idx, line in enumerate(lines):
        escaped = _escape_pdf_text(line)
        if idx == 0:
            stream_lines.append(f"({escaped}) Tj")
        else:
            stream_lines.append(f"T* ({escaped}) Tj")
    stream_lines.append("ET")
    stream_bytes = ("\n".join(stream_lines) + "\n").encode("ascii")

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        ),
    ]

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_offset = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def render_fixture_pdf(mode: FixtureMode) -> bytes:
    """Render deterministic scholarship bulletin PDF bytes using pure Python (m2)."""
    validated_mode = _validate_fixture_mode(mode)
    if validated_mode not in HTML_FIXTURE_MODES:
        raise ValueError(
            f"Fixture mode {validated_mode!r} does not render PDF announcements; "
            f"expected one of: {', '.join(sorted(HTML_FIXTURE_MODES))}"
        )
    items = _ANNOUNCEMENTS_BY_MODE.get(validated_mode, ())
    lines = [
        "Scholarship Announcements Bulletin",
        "ID | Title | Deadline | Stipend | Views",
    ]
    for item in items:
        lines.append(
            f"{item.id} | {item.title} | {item.deadline} | {item.stipend} | {item.views_text}"
        )
    return _build_minimal_pdf(lines)


def render_fixture_html(mode: FixtureMode) -> str:
    """Render deterministic HTML for any HTML-producing fixture mode without sockets."""
    validated_mode = _validate_fixture_mode(mode)
    if validated_mode not in HTML_FIXTURE_MODES:
        raise ValueError(
            f"Fixture mode {validated_mode!r} does not render HTML announcements; "
            f"expected one of: {', '.join(sorted(HTML_FIXTURE_MODES))}"
        )

    if validated_mode == "v3_spa_migration":
        return render_spa_fixture_html(api_path="/api/spa-announcements")

    if validated_mode == "v3_redesign":
        rendered_rows = "\n".join(
            _render_redesign_row_html(item) for item in _ANNOUNCEMENTS_BY_MODE["v3_redesign"]
        )
        return (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "  <head>\n"
            '    <meta charset="utf-8">\n'
            "    <title>Scholarship Grant Directory</title>\n"
            "  </head>\n"
            "  <body>\n"
            "    <main>\n"
            "      <h1>Scholarship Grant Directory</h1>\n"
            '      <section id="grant-directory">\n'
            '        <table class="grant-table">\n'
            "          <thead>\n"
            "            <tr>"
            "<th>Title</th><th>Deadline</th><th>Stipend</th><th>Views</th>"
            "</tr>\n"
            "          </thead>\n"
            "          <tbody>\n"
            f"{rendered_rows}\n"
            "          </tbody>\n"
            "        </table>\n"
            "      </section>\n"
            "    </main>\n"
            "  </body>\n"
            "</html>\n"
        )

    if validated_mode == "v3_layout":
        return (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "  <head>\n"
            '    <meta charset="utf-8">\n'
            "    <title>Scholarship Portal - Redesigned</title>\n"
            "  </head>\n"
            "  <body>\n"
            "    <main>\n"
            '      <div class="redesigned-broken">\n'
            "        <h2>Portal Redesign In Progress</h2>\n"
            "        <p>Scholarship cards have moved to an incompatible DOM layout.</p>\n"
            "      </div>\n"
            "    </main>\n"
            "  </body>\n"
            "</html>\n"
        )

    items = _ANNOUNCEMENTS_BY_MODE[validated_mode]
    if items:
        rendered_cards = "\n".join(_render_card_html(item) for item in items)
        section_body = f"\n{rendered_cards}\n      "
    else:
        section_body = ""

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="utf-8">\n'
        "    <title>Scholarship Announcements</title>\n"
        "  </head>\n"
        "  <body>\n"
        "    <main>\n"
        "      <h1>Scholarship Announcements</h1>\n"
        f'      <section id="announcements-list">{section_body}</section>\n'
        "    </main>\n"
        "  </body>\n"
        "</html>\n"
    )


def _render_detail_html(item: FixtureAnnouncement) -> str:
    escaped_id = html.escape(item.id, quote=True)
    escaped_title = html.escape(item.title, quote=False)
    escaped_deadline = html.escape(item.deadline, quote=False)
    escaped_views = html.escape(item.views_text, quote=False)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="utf-8">\n'
        f"    <title>{escaped_title} ({escaped_id})</title>\n"
        "  </head>\n"
        "  <body>\n"
        "    <main>\n"
        f'      <article class="announcement-detail" data-id="{escaped_id}">\n'
        f"        <h1>{escaped_title}</h1>\n"
        f'        <p class="announcement-id">{escaped_id}</p>\n'
        f'        <p class="announcement-deadline">{escaped_deadline}</p>\n'
        f'        <p class="announcement-stipend">{item.stipend}</p>\n'
        f'        <p class="announcement-views">{escaped_views}</p>\n'
        '        <p><a href="/announcements">Back to announcements</a></p>\n'
        "      </article>\n"
        "    </main>\n"
        "  </body>\n"
        "</html>\n"
    )


async def _build_error_or_redirect_response(
    mode: FixtureMode,
    *,
    delay_s: float,
    shutdown_event: asyncio.Event | None,
) -> Response | None:
    if mode == "fetch_error_403":
        return PlainTextResponse("Forbidden (fixture mode: fetch_error_403)", status_code=403)
    if mode == "fetch_error_429":
        return PlainTextResponse(
            "Too Many Requests (fixture mode: fetch_error_429)",
            status_code=429,
            headers={"Retry-After": "60"},
        )
    if mode == "fetch_error_timeout":
        if shutdown_event is not None:
            with suppress(TimeoutError):
                await asyncio.wait_for(shutdown_event.wait(), timeout=delay_s)
        else:
            await asyncio.sleep(delay_s)
        return PlainTextResponse(
            "Gateway Timeout (fixture mode: fetch_error_timeout)",
            status_code=504,
        )
    if mode == "redirect_ssrf":
        return RedirectResponse(url=SSRF_REDIRECT_TARGET, status_code=302)
    return None


def create_fixture_app(
    *,
    initial_mode: FixtureMode = "v1",
    timeout_delay_s: float = DEFAULT_TIMEOUT_DELAY_S,
) -> FastAPI:
    """Create an isolated standalone FastAPI scholarship announcements fixture app."""
    validated_mode = _validate_fixture_mode(initial_mode)
    validated_delay = _validate_timeout_delay(timeout_delay_s)

    app = FastAPI(title="FarenAI Scholarship Fixture", docs_url=None, redoc_url=None)
    app.state.fixture_mode = validated_mode
    app.state.timeout_delay_s = validated_delay
    app.state.shutdown_event = None

    @app.get("/_fixture/mode", response_model=FixtureModeState)
    async def get_fixture_mode() -> FixtureModeState:
        current_mode = cast(FixtureMode, app.state.fixture_mode)
        return FixtureModeState(mode=current_mode)

    @app.post("/_fixture/mode", response_model=FixtureModeState)
    async def set_fixture_mode(payload: FixtureModeState) -> FixtureModeState:
        app.state.fixture_mode = payload.mode
        return FixtureModeState(mode=payload.mode)

    @app.get("/announcements.pdf")
    async def get_announcements_pdf() -> Response:
        current_mode = cast(FixtureMode, app.state.fixture_mode)
        error_response = await _build_error_or_redirect_response(
            current_mode,
            delay_s=cast(float, app.state.timeout_delay_s),
            shutdown_event=cast(asyncio.Event | None, app.state.shutdown_event),
        )
        if error_response is not None:
            return error_response
        return Response(
            content=render_fixture_pdf(current_mode),
            status_code=200,
            media_type="application/pdf",
        )

    @app.get("/spa-announcements")
    async def get_spa_announcements() -> Response:
        current_mode = cast(FixtureMode, app.state.fixture_mode)
        error_response = await _build_error_or_redirect_response(
            current_mode,
            delay_s=cast(float, app.state.timeout_delay_s),
            shutdown_event=cast(asyncio.Event | None, app.state.shutdown_event),
        )
        if error_response is not None:
            return error_response
        return HTMLResponse(
            content=render_spa_fixture_html(api_path="/api/spa-announcements"),
            status_code=200,
        )

    @app.get("/api/spa-announcements")
    async def get_api_spa_announcements() -> Response:
        current_mode = cast(FixtureMode, app.state.fixture_mode)
        error_response = await _build_error_or_redirect_response(
            current_mode,
            delay_s=cast(float, app.state.timeout_delay_s),
            shutdown_event=cast(asyncio.Event | None, app.state.shutdown_event),
        )
        if error_response is not None:
            return error_response
        items = _ANNOUNCEMENTS_BY_MODE.get(current_mode, ())
        return JSONResponse(
            content={
                "mode": current_mode,
                "items": [
                    {
                        "id": item.id,
                        "title": item.title,
                        "deadline": item.deadline,
                        "stipend": item.stipend,
                        "views_text": item.views_text,
                        "url": f"/announcements/{item.id}",
                    }
                    for item in items
                ],
            },
            status_code=200,
        )

    @app.get("/announcements")
    async def get_announcements() -> Response:
        current_mode = cast(FixtureMode, app.state.fixture_mode)
        error_response = await _build_error_or_redirect_response(
            current_mode,
            delay_s=cast(float, app.state.timeout_delay_s),
            shutdown_event=cast(asyncio.Event | None, app.state.shutdown_event),
        )
        if error_response is not None:
            return error_response
        return HTMLResponse(content=render_fixture_html(current_mode), status_code=200)

    @app.get("/announcements/{item_id}")
    async def get_announcement_detail(item_id: str) -> Response:
        current_mode = cast(FixtureMode, app.state.fixture_mode)
        error_response = await _build_error_or_redirect_response(
            current_mode,
            delay_s=cast(float, app.state.timeout_delay_s),
            shutdown_event=cast(asyncio.Event | None, app.state.shutdown_event),
        )
        if error_response is not None:
            return error_response

        for item in _ANNOUNCEMENTS_BY_MODE.get(current_mode, ()):
            if item.id == item_id:
                return HTMLResponse(content=_render_detail_html(item), status_code=200)
        return PlainTextResponse(f"Announcement {item_id!r} not found", status_code=404)

    return app


class _NoSignalUvicornServer(uvicorn.Server):
    """Uvicorn server subclass that skips process-wide signal handler registration."""

    def install_signal_handlers(self) -> None:
        return None


def _bind_loopback_socket(host: str, port: int) -> tuple[socket.socket, str, int]:
    """Create, bind, and listen on a loopback-only TCP socket."""
    if host == "::1":
        family = socket.AF_INET6
        bind_ip = "::1"
    else:
        family = socket.AF_INET
        bind_ip = "127.0.0.1"

    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((bind_ip, port))
        sock.listen(128)
        actual_port = int(sock.getsockname()[1])
    except Exception:
        sock.close()
        raise
    return sock, bind_ip, actual_port


@asynccontextmanager
async def start_fixture_server(
    initial_mode: FixtureMode = "v1",
    host: str = "127.0.0.1",
    port: int = 0,
    timeout_delay_s: float = DEFAULT_TIMEOUT_DELAY_S,
) -> AsyncIterator[FixtureServerHandle]:
    """Run the standalone fixture app on a pre-bound loopback TCP socket."""
    normalized_host = _validate_loopback_host(host)
    validated_port = _validate_bind_port(port)
    app = create_fixture_app(initial_mode=initial_mode, timeout_delay_s=timeout_delay_s)

    sock, bind_ip, actual_port = _bind_loopback_socket(normalized_host, validated_port)
    base_url = (
        f"http://[::1]:{actual_port}"
        if normalized_host == "::1"
        else f"http://{normalized_host}:{actual_port}"
    )

    shutdown_event = asyncio.Event()
    app.state.shutdown_event = shutdown_event

    config = uvicorn.Config(
        app=app,
        host=bind_ip,
        port=actual_port,
        log_level="error",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=1,
    )
    server = _NoSignalUvicornServer(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))

    try:
        deadline = asyncio.get_running_loop().time() + _STARTUP_TIMEOUT_S
        while not server.started:
            if serve_task.done():
                serve_task.result()
                raise RuntimeError("Fixture uvicorn server exited before starting")
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError(
                    f"Timed out waiting for fixture uvicorn server on {base_url} to start"
                )
            await asyncio.sleep(0.01)

        yield FixtureServerHandle(host=normalized_host, port=actual_port, base_url=base_url)
    finally:
        shutdown_event.set()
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


@asynccontextmanager
async def start_ssrf_trap_server(
    host: str = "127.0.0.1",
    port: int = 0,
) -> AsyncIterator[SSRFTrapHandle]:
    """Run a standalone loopback SSRF trap server on a separate port recording every hit."""
    normalized_host = _validate_loopback_host(host)
    validated_port = _validate_bind_port(port)
    hits: list[str] = []

    trap_app = FastAPI(title="FarenAI SSRF Trap", docs_url=None, redoc_url=None)

    @trap_app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE", "HEAD"])
    async def trap_any(full_path: str, request: Request) -> Response:
        hits.append(f"{request.method} /{full_path}")
        return PlainTextResponse("SSRF_TRAP_HIT", status_code=200)

    sock, bind_ip, actual_port = _bind_loopback_socket(normalized_host, validated_port)
    base_url = (
        f"http://[::1]:{actual_port}"
        if normalized_host == "::1"
        else f"http://{normalized_host}:{actual_port}"
    )

    config = uvicorn.Config(
        app=trap_app,
        host=bind_ip,
        port=actual_port,
        log_level="error",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=1,
    )
    server = _NoSignalUvicornServer(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))

    try:
        deadline = asyncio.get_running_loop().time() + _STARTUP_TIMEOUT_S
        while not server.started:
            if serve_task.done():
                serve_task.result()
                raise RuntimeError("SSRF trap server exited before starting")
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError(f"Timed out waiting for SSRF trap server on {base_url}")
            await asyncio.sleep(0.01)

        yield SSRFTrapHandle(
            host=normalized_host,
            port=actual_port,
            base_url=base_url,
            hits=hits,
        )
    finally:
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


__all__ = [
    "DEFAULT_TIMEOUT_DELAY_S",
    "FIXTURE_LOOPBACK_HOSTS",
    "FixtureAnnouncement",
    "FixtureMode",
    "FixtureModeState",
    "FixtureServerHandle",
    "HTML_FIXTURE_MODES",
    "SSRFTrapHandle",
    "SSRF_REDIRECT_TARGET",
    "VALID_FIXTURE_MODES",
    "create_fixture_app",
    "render_fixture_html",
    "render_fixture_pdf",
    "render_spa_fixture_html",
    "start_fixture_server",
    "start_ssrf_trap_server",
]
