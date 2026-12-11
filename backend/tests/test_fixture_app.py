"""Tests for the standalone deterministic breakable scholarship fixture app (Task 8)."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from bs4 import BeautifulSoup

from faren.records.models import validate_record_batch
from faren.sandbox.base import SnapshotReader
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
    extract_fixture_announcements,
)
from faren.sources.models import SnapshotBundle, SnapshotDoc
from faren.testing import (
    FIXTURE_LOOPBACK_HOSTS,
    SSRF_REDIRECT_TARGET,
    VALID_FIXTURE_MODES,
    FixtureAnnouncement,
    FixtureMode,
    FixtureModeState,
    FixtureServerHandle,
    create_fixture_app,
    render_fixture_html,
    start_fixture_server,
)
from faren.testing.fixture_app import (
    FIXTURE_LOOPBACK_HOSTS as MODULE_FIXTURE_LOOPBACK_HOSTS,
)
from faren.testing.fixture_app import (
    SSRF_REDIRECT_TARGET as MODULE_SSRF_REDIRECT_TARGET,
)
from faren.testing.fixture_app import (
    VALID_FIXTURE_MODES as MODULE_VALID_FIXTURE_MODES,
)
from faren.testing.fixture_app import (
    FixtureAnnouncement as ModuleFixtureAnnouncement,
)
from faren.testing.fixture_app import (
    FixtureModeState as ModuleFixtureModeState,
)
from faren.testing.fixture_app import (
    FixtureServerHandle as ModuleFixtureServerHandle,
)
from faren.testing.fixture_app import (
    create_fixture_app as module_create_fixture_app,
)
from faren.testing.fixture_app import (
    render_fixture_html as module_render_fixture_html,
)
from faren.testing.fixture_app import (
    start_fixture_server as module_start_fixture_server,
)

HTML_MODES: tuple[FixtureMode, ...] = (
    "v1",
    "v1b",
    "v2",
    "v3_empty",
    "v3_layout",
    "v3_keydrift",
    "bulk_rotation",
)


def _parse_announcement_cards(html_text: str) -> list[dict[str, Any]]:
    """Parse announcement cards strictly according to the shared Task 8 / Task 10 DOM contract."""
    soup = BeautifulSoup(html_text, "lxml")
    section = soup.select_one("section#announcements-list")
    assert section is not None, "Expected <section id='announcements-list'> container"

    cards: list[dict[str, Any]] = []
    for article in section.select("article.announcement-card"):
        data_id = article.get("data-id")
        assert isinstance(data_id, str) and data_id

        title_h3 = article.select_one("h3.announcement-title")
        assert title_h3 is not None
        link = title_h3.select_one("a.announcement-link")
        assert link is not None
        href = link.get("href")
        assert isinstance(href, str)

        deadline_el = article.select_one("span.announcement-deadline")
        stipend_el = article.select_one("span.announcement-stipend")
        views_el = article.select_one("span.announcement-views")
        assert deadline_el is not None
        assert stipend_el is not None
        assert views_el is not None

        deadline_text = deadline_el.get_text(strip=True)
        # Ensure strict ISO YYYY-MM-DD date format.
        parsed_date = date.fromisoformat(deadline_text)
        assert parsed_date.isoformat() == deadline_text

        stipend_text = stipend_el.get_text(strip=True)
        assert stipend_text.isdigit(), f"Expected plain integer stipend, got {stipend_text!r}"

        cards.append(
            {
                "id": data_id,
                "title": link.get_text(strip=True),
                "href": href,
                "deadline": deadline_text,
                "stipend": int(stipend_text),
                "views_text": views_el.get_text(strip=True),
            }
        )
    return cards


async def test_fixture_mode_switching_and_determinism() -> None:
    """Mode inspection/switching, strict 422 validation, error/redirect modes, and determinism."""
    app = create_fixture_app()
    other_app = create_fixture_app(initial_mode="v2")

    transport = httpx.ASGITransport(app=app)
    other_transport = httpx.ASGITransport(app=other_app)
    async with (
        httpx.AsyncClient(
            transport=transport,
            base_url="http://fixture.test",
            follow_redirects=False,
        ) as client,
        httpx.AsyncClient(
            transport=other_transport,
            base_url="http://fixture-other.test",
            follow_redirects=False,
        ) as other_client,
    ):
        # Default mode is v1; separate app instance keeps its own isolated mode state.
        mode_resp = await client.get("/_fixture/mode")
        assert mode_resp.status_code == 200
        assert mode_resp.json() == {"mode": "v1"}

        other_mode_resp = await other_client.get("/_fixture/mode")
        assert other_mode_resp.status_code == 200
        assert other_mode_resp.json() == {"mode": "v2"}

        # Repeated GET /announcements returns byte-identical HTML matching render_fixture_html.
        first_v1 = await client.get("/announcements")
        second_v1 = await client.get("/announcements")
        assert first_v1.status_code == 200
        assert "text/html" in first_v1.headers["content-type"]
        assert first_v1.content == second_v1.content
        assert first_v1.text == render_fixture_html("v1")

        # Valid POST /_fixture/mode switches mode cleanly.
        switch_v2 = await client.post("/_fixture/mode", json={"mode": "v2"})
        assert switch_v2.status_code == 200
        assert switch_v2.json() == {"mode": "v2"}
        assert (await client.get("/_fixture/mode")).json() == {"mode": "v2"}
        v2_resp = await client.get("/announcements")
        assert v2_resp.status_code == 200
        assert v2_resp.text == render_fixture_html("v2")
        assert v2_resp.content != first_v1.content

        # Invalid POST /_fixture/mode payloads return 422 and do not mutate current mode.
        invalid_payloads: list[dict[str, Any]] = [
            {"mode": "invalid_mode"},
            {},
            {"mode": "v1", "unexpected": True},
            {"mode": 42},
        ]
        for payload in invalid_payloads:
            bad = await client.post("/_fixture/mode", json=payload)
            assert bad.status_code == 422, (
                f"Expected 422 for payload {payload!r}, got {bad.status_code}"
            )
        assert (await client.get("/_fixture/mode")).json() == {"mode": "v2"}

        # Error and SSRF redirect modes.
        assert (
            await client.post("/_fixture/mode", json={"mode": "fetch_error_403"})
        ).status_code == 200
        resp_403 = await client.get("/announcements")
        assert resp_403.status_code == 403

        assert (
            await client.post("/_fixture/mode", json={"mode": "fetch_error_429"})
        ).status_code == 200
        resp_429 = await client.get("/announcements")
        assert resp_429.status_code == 429

        assert (
            await client.post("/_fixture/mode", json={"mode": "redirect_ssrf"})
        ).status_code == 200
        resp_ssrf = await client.get("/announcements")
        assert resp_ssrf.status_code == 302
        assert resp_ssrf.headers["location"] == "http://169.254.169.254/latest/meta-data/"
        assert resp_ssrf.headers["location"] == SSRF_REDIRECT_TARGET

        # Other app instance remained untouched throughout.
        assert (await other_client.get("/_fixture/mode")).json() == {"mode": "v2"}


async def test_render_fixture_html_exact_dom_contract_and_v1_v2_diff() -> None:
    """Verify exact DOM structure, pinned v1->v2 diff values, and pure HTML determinism."""
    v1_html = render_fixture_html("v1")
    v2_html = render_fixture_html("v2")
    assert v1_html == render_fixture_html("v1")
    assert v2_html == render_fixture_html("v2")

    v1_cards = _parse_announcement_cards(v1_html)
    v2_cards = _parse_announcement_cards(v2_html)

    assert [c["id"] for c in v1_cards] == [f"SCH-2026-0{i}" for i in range(1, 7)]
    assert [c["id"] for c in v2_cards] == [
        "SCH-2026-01",
        "SCH-2026-02",
        "SCH-2026-03",
        "SCH-2026-04",
        "SCH-2026-05",
        "SCH-2026-07",
    ]

    v1_by_id = {c["id"]: c for c in v1_cards}
    v2_by_id = {c["id"]: c for c in v2_cards}

    # All titles distinct and hrefs match /announcements/{id}.
    assert len({c["title"] for c in v1_cards}) == 6
    assert len({c["title"] for c in v2_cards}) == 6
    for card in [*v1_cards, *v2_cards]:
        assert card["href"] == f"/announcements/{card['id']}"
        assert card["title"]
        assert card["views_text"]
        assert card["stipend"] > 0

    # Pinned volatile-only change on SCH-2026-01: views_text "142 views" -> "209 views".
    assert v1_by_id["SCH-2026-01"]["views_text"] == "142 views"
    assert v2_by_id["SCH-2026-01"]["views_text"] == "209 views"
    for field in ("title", "href", "deadline", "stipend"):
        assert v1_by_id["SCH-2026-01"][field] == v2_by_id["SCH-2026-01"][field]

    # Pinned changed item #1: SCH-2026-02 stipend 1500 -> 1850 only.
    assert v1_by_id["SCH-2026-02"]["stipend"] == 1500
    assert v2_by_id["SCH-2026-02"]["stipend"] == 1850
    for field in ("title", "href", "deadline", "views_text"):
        assert v1_by_id["SCH-2026-02"][field] == v2_by_id["SCH-2026-02"][field]

    # Pinned changed item #2: SCH-2026-04 deadline 2026-11-15 -> 2026-12-01 only.
    assert v1_by_id["SCH-2026-04"]["deadline"] == "2026-11-15"
    assert v2_by_id["SCH-2026-04"]["deadline"] == "2026-12-01"
    for field in ("title", "href", "stipend", "views_text"):
        assert v1_by_id["SCH-2026-04"][field] == v2_by_id["SCH-2026-04"][field]

    # Completely unchanged items: SCH-2026-03 and SCH-2026-05.
    assert v1_by_id["SCH-2026-03"] == v2_by_id["SCH-2026-03"]
    assert v1_by_id["SCH-2026-05"] == v2_by_id["SCH-2026-05"]

    # Gone and new items: SCH-2026-06 removed, SCH-2026-07 added with distinct title.
    assert "SCH-2026-06" not in v2_by_id
    assert "SCH-2026-07" not in v1_by_id
    assert v2_by_id["SCH-2026-07"]["title"] not in {c["title"] for c in v1_cards}

    # Non-HTML modes raise ValueError when passed to render_fixture_html.
    for non_html_mode in (
        "fetch_error_403",
        "fetch_error_429",
        "fetch_error_timeout",
        "redirect_ssrf",
    ):
        with pytest.raises(ValueError, match="HTML"):
            render_fixture_html(non_html_mode)

    with pytest.raises(ValueError, match="Unknown fixture mode"):
        render_fixture_html("not_a_mode")  # type: ignore[arg-type]


async def test_render_fixture_html_v3_empty_v3_layout_keydrift_and_bulk_rotation() -> None:
    """Verify v3_empty, v3_layout, v3_keydrift, and bulk_rotation DOM and data invariants."""
    v1_cards = _parse_announcement_cards(render_fixture_html("v1"))
    v2_cards = _parse_announcement_cards(render_fixture_html("v2"))

    # v3_empty: valid <section id="announcements-list"> with 0 cards.
    empty_html = render_fixture_html("v3_empty")
    empty_cards = _parse_announcement_cards(empty_html)
    assert empty_cards == []

    # v3_layout: omits <section id="announcements-list"> completely; renders redesigned-broken.
    layout_html = render_fixture_html("v3_layout")
    layout_soup = BeautifulSoup(layout_html, "lxml")
    assert layout_soup.select_one("section#announcements-list") is None
    assert "announcements-list" not in layout_html
    assert layout_soup.select("article.announcement-card") == []
    broken_div = layout_soup.select_one("div.redesigned-broken")
    assert broken_div is not None
    assert broken_div.get_text(strip=True)

    # v3_keydrift: identical 6 items to v1 with IDs & hrefs renamed LEGACY-01..LEGACY-06.
    keydrift_cards = _parse_announcement_cards(render_fixture_html("v3_keydrift"))
    assert [c["id"] for c in keydrift_cards] == [f"LEGACY-0{i}" for i in range(1, 7)]
    for v1_item, kd_item in zip(v1_cards, keydrift_cards, strict=True):
        assert kd_item["href"] == f"/announcements/{kd_item['id']}"
        assert kd_item["title"] == v1_item["title"]
        assert kd_item["deadline"] == v1_item["deadline"]
        assert kd_item["stipend"] == v1_item["stipend"]
        assert kd_item["views_text"] == v1_item["views_text"]

    # bulk_rotation: 6 completely different seasonal items AUTUMN-01..AUTUMN-06.
    bulk_cards = _parse_announcement_cards(render_fixture_html("bulk_rotation"))
    assert [c["id"] for c in bulk_cards] == [f"AUTUMN-0{i}" for i in range(1, 7)]
    assert len({c["title"] for c in bulk_cards}) == 6
    prior_titles = {c["title"] for c in [*v1_cards, *v2_cards]}
    prior_deadlines = {c["deadline"] for c in [*v1_cards, *v2_cards]}
    prior_stipends = {c["stipend"] for c in [*v1_cards, *v2_cards]}
    prior_fingerprints = {(c["title"], c["deadline"], c["stipend"]) for c in [*v1_cards, *v2_cards]}
    for item in bulk_cards:
        assert item["href"] == f"/announcements/{item['id']}"
        assert item["title"] not in prior_titles
        assert item["deadline"] not in prior_deadlines
        assert item["stipend"] not in prior_stipends
        assert (item["title"], item["deadline"], item["stipend"]) not in prior_fingerprints

    # Verify HTTP /announcements matches render_fixture_html for every HTML mode.
    app = create_fixture_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://fixture.test",
    ) as client:
        for mode in HTML_MODES:
            assert (await client.post("/_fixture/mode", json={"mode": mode})).status_code == 200
            resp = await client.get("/announcements")
            assert resp.status_code == 200
            assert "text/html" in resp.headers["content-type"]
            assert resp.text == render_fixture_html(mode)


async def test_v1b_fixture_mode_distinct_records_endpoints_and_builtin_extraction() -> None:
    """v1b provides 6 distinct SCH-2026-11..16 records, identical DOM, and clean builtin parse."""
    v1_cards = _parse_announcement_cards(render_fixture_html("v1"))
    v2_cards = _parse_announcement_cards(render_fixture_html("v2"))
    v1b_html = render_fixture_html("v1b")
    assert v1b_html == render_fixture_html("v1b")

    v1b_cards = _parse_announcement_cards(v1b_html)
    expected_ids = [f"SCH-2026-{idx}" for idx in range(11, 17)]
    assert [card["id"] for card in v1b_cards] == expected_ids
    assert len({card["title"] for card in v1b_cards}) == 6
    assert len({card["deadline"] for card in v1b_cards}) == 6
    assert len({card["stipend"] for card in v1b_cards}) == 6

    prior_cards = [*v1_cards, *v2_cards]
    prior_ids = {card["id"] for card in prior_cards}
    prior_titles = {card["title"] for card in prior_cards}
    prior_deadlines = {card["deadline"] for card in prior_cards}
    prior_stipends = {card["stipend"] for card in prior_cards}

    for card in v1b_cards:
        assert card["id"] not in prior_ids
        assert card["title"] not in prior_titles
        assert card["deadline"] not in prior_deadlines
        assert card["stipend"] not in prior_stipends
        assert card["href"] == f"/announcements/{card['id']}"
        assert card["views_text"]
        assert card["stipend"] > 0

    # Verify HTTP mode switch, /announcements, and /announcements/SCH-2026-11..16 detail routes.
    app = create_fixture_app(initial_mode="v1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://fixture.test",
    ) as client:
        switch_resp = await client.post("/_fixture/mode", json={"mode": "v1b"})
        assert switch_resp.status_code == 200
        assert switch_resp.json() == {"mode": "v1b"}
        assert (await client.get("/_fixture/mode")).json() == {"mode": "v1b"}

        list_resp = await client.get("/announcements")
        assert list_resp.status_code == 200
        assert "text/html" in list_resp.headers["content-type"]
        assert list_resp.text == v1b_html

        detail_11 = await client.get("/announcements/SCH-2026-11")
        assert detail_11.status_code == 200
        assert "text/html" in detail_11.headers["content-type"]
        assert "SCH-2026-11" in detail_11.text
        assert v1b_cards[0]["title"] in detail_11.text

        for item_id in expected_ids:
            assert (await client.get(f"/announcements/{item_id}")).status_code == 200
        assert (await client.get("/announcements/SCH-2026-01")).status_code == 404
        assert (await client.get("/announcements/SCH-2026-07")).status_code == 404

    # Verify built-in fixture_announcements extractor parses and validates all 6 v1b records.
    raw_bytes = v1b_html.encode("utf-8")
    seed_url = "http://127.0.0.1:8765/announcements"
    bundle = SnapshotBundle(
        bundle_id="bnd_v1b_test",
        source_id="src_v1b_test",
        fetched_at=datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
        documents=[
            SnapshotDoc(
                url=seed_url,
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=hashlib.sha256(raw_bytes).hexdigest(),
                raw_bytes_path="doc_v1b.html",
            )
        ],
    )
    reader = SnapshotReader.from_mapping(bundle, {"doc_v1b.html": raw_bytes})
    logs: list[tuple[str, str]] = []
    extracted = extract_fixture_announcements(reader, lambda level, msg: logs.append((level, msg)))
    spec = build_fixture_announcements_spec(seed_url)
    validated, fill_rate, errors = validate_record_batch(
        extracted, spec.record_schema, spec.record_key
    )
    assert errors == []
    assert len(validated) == 6
    assert fill_rate == pytest.approx(1.0)
    assert [key for key, _ in validated] == expected_ids
    for record in extracted:
        assert record["url"] == f"http://127.0.0.1:8765/announcements/{record['id']}"
    assert logs


async def test_fixture_v3_redesign_renders_same_six_v1_keys_in_incompatible_dom() -> None:
    """v3_redesign keeps the exact 6 v1 keys in a table layout that breaks v1 card selectors."""
    v1_cards = _parse_announcement_cards(render_fixture_html("v1"))
    redesign_html = render_fixture_html("v3_redesign")
    assert redesign_html == render_fixture_html("v3_redesign")

    soup = BeautifulSoup(redesign_html, "lxml")
    assert soup.select("article.announcement-card") == []
    assert soup.select("section#announcements-list") == []

    rows = soup.select("table.grant-table tbody tr.grant-row")
    assert len(rows) == 6
    parsed_ids = [str(row.get("data-grant-code")) for row in rows]
    assert parsed_ids == [card["id"] for card in v1_cards]
    for row, v1_card in zip(rows, v1_cards, strict=True):
        link = row.select_one("td.grant-title a")
        assert link is not None
        assert link.get_text(strip=True) == v1_card["title"]
        assert link.get("href") == v1_card["href"]
        deadline_td = row.select_one("td.grant-deadline")
        stipend_td = row.select_one("td.grant-stipend")
        views_td = row.select_one("td.grant-views")
        assert deadline_td is not None and deadline_td.get_text(strip=True) == v1_card["deadline"]
        assert stipend_td is not None and int(stipend_td.get_text(strip=True)) == v1_card["stipend"]
        assert views_td is not None and views_td.get_text(strip=True) == v1_card["views_text"]

    # Built-in v1 card extractor raises ValueError on v3_redesign (proving incompatible DOM).
    raw_bytes = redesign_html.encode("utf-8")
    bundle = SnapshotBundle(
        bundle_id="bnd_v3_redesign",
        source_id="src_v3_redesign",
        fetched_at=datetime(2026, 12, 11, 12, 0, tzinfo=UTC),
        documents=[
            SnapshotDoc(
                url="http://127.0.0.1:8765/announcements",
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=hashlib.sha256(raw_bytes).hexdigest(),
                raw_bytes_path="doc_redesign.html",
            )
        ],
    )
    reader = SnapshotReader.from_mapping(bundle, {"doc_redesign.html": raw_bytes})
    with pytest.raises(ValueError, match="announcements-list"):
        extract_fixture_announcements(reader, lambda _l, _m: None)

    # HTTP mode switch + detail route work cleanly for v3_redesign.
    app = create_fixture_app(initial_mode="v1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://fixture.test",
    ) as client:
        switch = await client.post("/_fixture/mode", json={"mode": "v3_redesign"})
        assert switch.status_code == 200
        assert switch.json() == {"mode": "v3_redesign"}
        page = await client.get("/announcements")
        assert page.status_code == 200
        assert page.text == redesign_html
        detail = await client.get("/announcements/SCH-2026-01")
        assert detail.status_code == 200
        assert "Graduate Robotics Fellowship" in detail.text


async def test_announcement_detail_endpoint_and_error_modes() -> None:
    """Detail route serves deterministic item HTML for active mode, 404 when absent, or error."""
    app = create_fixture_app(initial_mode="v1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://fixture.test",
        follow_redirects=False,
    ) as client:
        detail_1 = await client.get("/announcements/SCH-2026-01")
        detail_2 = await client.get("/announcements/SCH-2026-01")
        assert detail_1.status_code == 200
        assert "text/html" in detail_1.headers["content-type"]
        assert detail_1.content == detail_2.content
        assert "SCH-2026-01" in detail_1.text
        assert "142 views" in detail_1.text
        assert 'href="/announcements"' in detail_1.text

        assert (await client.get("/announcements/SCH-2026-07")).status_code == 404
        assert (await client.get("/announcements/DOES-NOT-EXIST")).status_code == 404

        # Switch to v2: SCH-2026-06 gone (404), SCH-2026-07 present (200), SCH-2026-02 updated.
        assert (await client.post("/_fixture/mode", json={"mode": "v2"})).status_code == 200
        assert (await client.get("/announcements/SCH-2026-06")).status_code == 404
        detail_v2_new = await client.get("/announcements/SCH-2026-07")
        assert detail_v2_new.status_code == 200
        assert "SCH-2026-07" in detail_v2_new.text
        detail_v2_updated = await client.get("/announcements/SCH-2026-02")
        assert detail_v2_updated.status_code == 200
        assert "1850" in detail_v2_updated.text

        # Switch to v3_keydrift and bulk_rotation.
        assert (
            await client.post("/_fixture/mode", json={"mode": "v3_keydrift"})
        ).status_code == 200
        assert (await client.get("/announcements/LEGACY-01")).status_code == 200
        assert (await client.get("/announcements/SCH-2026-01")).status_code == 404

        assert (
            await client.post("/_fixture/mode", json={"mode": "bulk_rotation"})
        ).status_code == 200
        assert (await client.get("/announcements/AUTUMN-01")).status_code == 200
        assert (await client.get("/announcements/LEGACY-01")).status_code == 404

        # v3_empty and v3_layout have no active announcement detail pages.
        for empty_like in ("v3_empty", "v3_layout"):
            assert (
                await client.post("/_fixture/mode", json={"mode": empty_like})
            ).status_code == 200
            assert (await client.get("/announcements/SCH-2026-01")).status_code == 404

        # Error and redirect modes behave consistently on detail route too.
        assert (
            await client.post("/_fixture/mode", json={"mode": "fetch_error_403"})
        ).status_code == 200
        assert (await client.get("/announcements/SCH-2026-01")).status_code == 403

        assert (
            await client.post("/_fixture/mode", json={"mode": "fetch_error_429"})
        ).status_code == 200
        assert (await client.get("/announcements/SCH-2026-01")).status_code == 429

        assert (
            await client.post("/_fixture/mode", json={"mode": "redirect_ssrf"})
        ).status_code == 200
        redirect_resp = await client.get("/announcements/SCH-2026-01")
        assert redirect_resp.status_code == 302
        assert redirect_resp.headers["location"] == SSRF_REDIRECT_TARGET


async def test_fetch_error_timeout_sleeps_configured_delay_and_shuts_down_promptly() -> None:
    """fetch_error_timeout delays by timeout_delay_s and never stalls server teardown."""
    # Direct ASGI test: completes after >= configured delay and returns 504.
    app = create_fixture_app(initial_mode="fetch_error_timeout", timeout_delay_s=0.06)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://fixture.test",
    ) as client:
        start = time.monotonic()
        resp = await client.get("/announcements")
        elapsed = time.monotonic() - start
        assert resp.status_code == 504
        assert elapsed >= 0.05

    # Real socket test: client with shorter timeout gets TimeoutException and teardown is fast.
    teardown_start: float = 0.0
    async with start_fixture_server(
        initial_mode="fetch_error_timeout",
        host="127.0.0.1",
        port=0,
        timeout_delay_s=2.0,
    ) as handle:
        async with httpx.AsyncClient(trust_env=False, timeout=0.08) as client:
            with pytest.raises(httpx.TimeoutException):
                await client.get(f"{handle.base_url}/announcements")
        teardown_start = time.monotonic()

    teardown_elapsed = time.monotonic() - teardown_start
    assert teardown_elapsed < 1.5


async def test_start_fixture_server_ephemeral_port_lifecycle_and_loopback_hosts() -> None:
    """start_fixture_server pre-binds ephemeral loopback ports and shuts down cleanly."""
    closed_base_url: str = ""
    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as handle:
        assert isinstance(handle, FixtureServerHandle)
        assert handle.host == "127.0.0.1"
        assert 1 <= handle.port <= 65535
        assert handle.base_url == f"http://127.0.0.1:{handle.port}"
        closed_base_url = handle.base_url

        with pytest.raises(dataclasses.FrozenInstanceError):
            handle.port = 9999  # type: ignore[misc]

        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            assert (await client.get(f"{handle.base_url}/_fixture/mode")).json() == {"mode": "v1"}
            v1_resp = await client.get(f"{handle.base_url}/announcements")
            assert v1_resp.status_code == 200
            assert v1_resp.text == render_fixture_html("v1")

            assert (
                await client.post(f"{handle.base_url}/_fixture/mode", json={"mode": "v2"})
            ).json() == {"mode": "v2"}
            v2_resp = await client.get(f"{handle.base_url}/announcements")
            assert v2_resp.status_code == 200
            assert v2_resp.text == render_fixture_html("v2")

            assert (
                await client.post(
                    f"{handle.base_url}/_fixture/mode", json={"mode": "redirect_ssrf"}
                )
            ).status_code == 200
            redirect_resp = await client.get(f"{handle.base_url}/announcements")
            assert redirect_resp.status_code == 302
            assert redirect_resp.headers["location"] == SSRF_REDIRECT_TARGET

    # After context exit, server socket must be closed and unreachable.
    async with httpx.AsyncClient(trust_env=False, timeout=1.0) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get(f"{closed_base_url}/_fixture/mode")

    # Exception inside the context manager still shuts down the server cleanly.
    error_base_url: str = ""
    with pytest.raises(RuntimeError, match="caller failure"):
        async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as err_handle:
            error_base_url = err_handle.base_url
            raise RuntimeError("caller failure")
    async with httpx.AsyncClient(trust_env=False, timeout=1.0) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get(f"{error_base_url}/_fixture/mode")

    # Verify localhost and IPv6 ::1 loopback hosts work with bracketed base_url for ::1.
    async with start_fixture_server(initial_mode="v3_empty", host="localhost", port=0) as lh:
        assert lh.host == "localhost"
        assert lh.base_url == f"http://localhost:{lh.port}"
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.get(f"{lh.base_url}/_fixture/mode")).json() == {"mode": "v3_empty"}

    async with start_fixture_server(initial_mode="v1", host="::1", port=0) as v6:
        assert v6.host == "::1"
        assert v6.base_url == f"http://[::1]:{v6.port}"
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.get(f"{v6.base_url}/_fixture/mode")).json() == {"mode": "v1"}


async def test_fixture_validation_guards_and_loopback_enforcement() -> None:
    """Reject non-loopback hosts, invalid ports, invalid modes, and invalid timeout delays."""
    with pytest.raises(ValueError, match="Unknown fixture mode"):
        create_fixture_app(initial_mode="bogus")  # type: ignore[arg-type]

    for bad_delay in (0.0, -1.0, float("nan"), float("inf"), float("-inf"), True):
        with pytest.raises(ValueError, match="timeout_delay_s"):
            create_fixture_app(timeout_delay_s=bad_delay)

    for bad_host in (
        "0.0.0.0",
        "::",
        "192.168.1.10",
        "example.com",
        "",
        "127.0.0.2",
        "127.0.0.1:8000",
        "localhost ",
    ):
        with pytest.raises(ValueError, match="loopback"):
            async with start_fixture_server(host=bad_host):
                pytest.fail(f"Non-loopback host {bad_host!r} should have been rejected")

    for bad_port in (-1, 65536, True):
        with pytest.raises(ValueError, match="port"):
            async with start_fixture_server(port=bad_port):
                pytest.fail(f"Invalid port {bad_port!r} should have been rejected")


def test_fixture_app_exports_and_import_isolation() -> None:
    """Verify testing package re-exports and strict independence from faren.api and randomness."""
    assert FIXTURE_LOOPBACK_HOSTS is MODULE_FIXTURE_LOOPBACK_HOSTS
    assert SSRF_REDIRECT_TARGET is MODULE_SSRF_REDIRECT_TARGET
    assert VALID_FIXTURE_MODES is MODULE_VALID_FIXTURE_MODES
    assert FixtureAnnouncement is ModuleFixtureAnnouncement
    assert FixtureModeState is ModuleFixtureModeState
    assert FixtureServerHandle is ModuleFixtureServerHandle
    assert create_fixture_app is module_create_fixture_app
    assert render_fixture_html is module_render_fixture_html
    assert start_fixture_server is module_start_fixture_server

    assert VALID_FIXTURE_MODES == frozenset(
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
            "fetch_error_403",
            "fetch_error_429",
            "fetch_error_timeout",
            "redirect_ssrf",
        }
    )
    assert FIXTURE_LOOPBACK_HOSTS == frozenset({"127.0.0.1", "::1", "localhost"})

    testing_dir = Path(__file__).resolve().parents[1] / "faren" / "testing"
    for py_file in (testing_dir / "__init__.py", testing_dir / "fixture_app.py"):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert not alias.name.startswith("faren.api"), f"{py_file} imports faren.api"
                    assert root not in {"openai", "anthropic", "random", "datetime"}, (
                        f"{py_file} imports forbidden module {alias.name!r}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                root = node.module.split(".")[0]
                assert not node.module.startswith("faren.api"), f"{py_file} imports faren.api"
                assert root not in {"openai", "anthropic", "random", "datetime"}, (
                    f"{py_file} imports forbidden module {node.module!r}"
                )
