"""Unit and L1 SnapshotStore integration tests for built-in extractors (Task 10)."""

from __future__ import annotations

import ast
import hashlib
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.snapshot_store import SnapshotStore
from faren.records.models import Expectations, FieldDef, validate_record_batch
from faren.sandbox.base import SandboxLogLevel, SandboxRequest, SnapshotReader
from faren.sandbox.builtin_runner import BuiltinExtractorRegistry, BuiltinExtractorRunner
from faren.sources import (
    FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID as PACKAGE_EXTRACTOR_ID,
)
from faren.sources import (
    build_fixture_announcements_schema as package_build_schema,
)
from faren.sources import (
    build_fixture_announcements_spec as package_build_spec,
)
from faren.sources import (
    create_default_builtin_registry as package_create_registry,
)
from faren.sources import (
    extract_fixture_announcements as package_extract_fixture,
)
from faren.sources.builtin_extractors import (
    FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID,
    build_fixture_announcements_schema,
    build_fixture_announcements_spec,
    create_default_builtin_registry,
    extract_fixture_announcements,
)
from faren.sources.models import BuiltinExtractorRef, SnapshotBundle, SnapshotDoc, SourceSpec
from faren.testing.fixture_app import FixtureMode, render_fixture_html

_FETCHED_AT = datetime(2026, 12, 9, 22, 15, 0, tzinfo=UTC)
_SEED_URL = "http://127.0.0.1:8765/announcements"


def _make_log_collector() -> tuple[list[tuple[SandboxLogLevel, str]], Any]:
    entries: list[tuple[SandboxLogLevel, str]] = []

    def _log(level: SandboxLogLevel, message: str) -> None:
        entries.append((level, message))

    return entries, _log


def _save_html_bundle(
    store: SnapshotStore,
    *,
    html_text: str,
    bundle_id: str,
    url: str = _SEED_URL,
    source_id: str = "src_fixture_test",
) -> SnapshotBundle:
    raw_bytes = html_text.encode("utf-8")
    doc = FetchedDocument(
        url=url,
        status_code=200,
        content_type="text/html; charset=utf-8",
        raw_bytes=raw_bytes,
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
    )
    return store.save_bundle(
        source_id=source_id,
        documents=[doc],
        fetched_at=_FETCHED_AT,
        bundle_id=bundle_id,
    )


def _in_memory_reader(
    html_text: str,
    *,
    url: str = _SEED_URL,
    rel_path: str = "nonexistent_dir/doc_000.bin",
) -> SnapshotReader:
    raw_bytes = html_text.encode("utf-8")
    bundle = SnapshotBundle(
        bundle_id="bnd_in_memory",
        source_id="src_in_memory",
        fetched_at=_FETCHED_AT,
        documents=[
            SnapshotDoc(
                url=url,
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=hashlib.sha256(raw_bytes).hexdigest(),
                raw_bytes_path=rel_path,
            )
        ],
    )
    return SnapshotReader.from_mapping(bundle, {rel_path: raw_bytes})


def _wrap_cards(*cards_html: str) -> str:
    body = "\n".join(cards_html)
    return (
        "<!DOCTYPE html>\n"
        "<html><body><main>"
        f'<section id="announcements-list">{body}</section>'
        "</main></body></html>"
    )


def _card_html(
    *,
    data_id: str | None = "ID-1",
    title: str | None = "Title",
    href: str | None = "/a/1",
    include_h3: bool = True,
    include_link: bool = True,
    deadline: str | None = "2026-10-15",
    stipend: str | None = "1500",
    views: str | None = "10 views",
) -> str:
    id_attr = f' data-id="{data_id}"' if data_id is not None else ""
    parts: list[str] = [f'<article class="announcement-card"{id_attr}>']
    if include_link:
        href_attr = f' href="{href}"' if href is not None else ""
        link_markup = f'<a class="announcement-link"{href_attr}>{title or ""}</a>'
    else:
        link_markup = title or ""
    if include_h3:
        parts.append(f'  <h3 class="announcement-title">{link_markup}</h3>')
    else:
        parts.append(f"  {link_markup}")
    if deadline is not None:
        parts.append(f'  <span class="announcement-deadline">{deadline}</span>')
    if stipend is not None:
        parts.append(f'  <span class="announcement-stipend">{stipend}</span>')
    if views is not None:
        parts.append(f'  <span class="announcement-views">{views}</span>')
    parts.append("</article>")
    return "\n".join(parts)


def test_schema_spec_and_package_exports() -> None:
    """Schema, SourceSpec, and package re-exports match Task 10 contracts verbatim."""
    assert FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID == "fixture_announcements_v1"
    assert PACKAGE_EXTRACTOR_ID == FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID
    assert package_build_schema is build_fixture_announcements_schema
    assert package_build_spec is build_fixture_announcements_spec
    assert package_extract_fixture is extract_fixture_announcements
    assert package_create_registry is create_default_builtin_registry

    schema = build_fixture_announcements_schema()
    assert schema.fields == [
        FieldDef(name="id", type="str", required=True, track_changes=True),
        FieldDef(name="title", type="str", required=True, track_changes=True),
        FieldDef(name="deadline", type="date", required=True, track_changes=True),
        FieldDef(name="stipend", type="int", required=True, track_changes=True),
        FieldDef(name="url", type="url", required=True, track_changes=True),
        FieldDef(name="views_text", type="str", required=False, track_changes=False),
    ]

    spec = build_fixture_announcements_spec(_SEED_URL)
    assert isinstance(spec, SourceSpec)
    assert spec.version == 1
    assert spec.fetch_plan.seed_urls == [_SEED_URL]
    assert spec.fetch_plan.tier == "static_http"
    assert spec.fetch_plan.max_pages == 1
    assert spec.record_schema == schema
    assert spec.record_key == ["id"]
    assert spec.expectations == Expectations(
        min_records=1,
        can_be_empty=False,
        max_drop_ratio=0.7,
        max_churn_ratio=0.7,
    )
    assert spec.extractor == BuiltinExtractorRef(builtin_id="fixture_announcements_v1")
    assert SourceSpec.model_validate_json(spec.model_dump_json()) == spec

    with pytest.raises(ValidationError):
        build_fixture_announcements_spec("not-a-valid-url")


def test_extract_fixture_html_via_snapshot_reader_for_all_modes(tmp_path: Path) -> None:
    """Extract all 7 fixture HTML modes via real SnapshotStore + SnapshotReader (no sockets)."""
    store = SnapshotStore(tmp_path / "snapshots")
    spec = build_fixture_announcements_spec(_SEED_URL)

    bundles: dict[FixtureMode, SnapshotBundle] = {}
    for mode in ("v1", "v1b", "v2", "v3_empty", "v3_layout", "v3_keydrift", "bulk_rotation"):
        bundles[mode] = _save_html_bundle(
            store,
            html_text=render_fixture_html(mode),
            bundle_id=f"bnd_{mode}",
        )

    # v1: 6 valid records passing validate_record_batch (fill_rate == 1.0, absolute http:// urls)
    v1_logs, v1_log_cb = _make_log_collector()
    v1_records = extract_fixture_announcements(store.open_reader(bundles["v1"]), v1_log_cb)
    v1_validated, v1_fill_rate, v1_errors = validate_record_batch(
        v1_records, spec.record_schema, spec.record_key
    )
    assert v1_errors == []
    assert len(v1_validated) == 6
    assert v1_fill_rate == pytest.approx(1.0)
    assert [key for key, _ in v1_validated] == [f"SCH-2026-0{i}" for i in range(1, 7)]
    for record in v1_records:
        assert isinstance(record["stipend"], int) and not isinstance(record["stipend"], bool)
        assert record["url"] == f"http://127.0.0.1:8765/announcements/{record['id']}"
    assert v1_logs

    v1_by_id = {rec["id"]: rec for rec in v1_records}

    # v1b: 6 distinct valid records SCH-2026-11..16 with zero key/title overlap vs v1
    _, v1b_log_cb = _make_log_collector()
    v1b_records = extract_fixture_announcements(store.open_reader(bundles["v1b"]), v1b_log_cb)
    v1b_validated, v1b_fill_rate, v1b_errors = validate_record_batch(
        v1b_records, spec.record_schema, spec.record_key
    )
    assert v1b_errors == []
    assert len(v1b_validated) == 6
    assert v1b_fill_rate == pytest.approx(1.0)
    assert [key for key, _ in v1b_validated] == [f"SCH-2026-{i}" for i in range(11, 17)]
    assert {rec["title"] for rec in v1b_records}.isdisjoint({rec["title"] for rec in v1_records})
    for record in v1b_records:
        assert isinstance(record["stipend"], int) and not isinstance(record["stipend"], bool)
        assert record["url"] == f"http://127.0.0.1:8765/announcements/{record['id']}"

    # v2: 6 valid records with SCH-2026-07 added, SCH-2026-06 absent, updated fields
    _, v2_log_cb = _make_log_collector()
    v2_records = extract_fixture_announcements(store.open_reader(bundles["v2"]), v2_log_cb)
    v2_validated, v2_fill_rate, v2_errors = validate_record_batch(
        v2_records, spec.record_schema, spec.record_key
    )
    assert v2_errors == []
    assert len(v2_validated) == 6
    assert v2_fill_rate == pytest.approx(1.0)
    v2_by_id = {rec["id"]: rec for rec in v2_records}
    assert "SCH-2026-07" in v2_by_id
    assert "SCH-2026-06" not in v2_by_id
    assert v2_by_id["SCH-2026-01"]["views_text"] == "209 views"
    assert v2_by_id["SCH-2026-02"]["stipend"] == 1850
    assert v2_by_id["SCH-2026-04"]["deadline"] == "2026-12-01"
    assert v2_by_id["SCH-2026-03"] == v1_by_id["SCH-2026-03"]
    assert v2_by_id["SCH-2026-05"] == v1_by_id["SCH-2026-05"]
    assert v2_by_id["SCH-2026-07"]["url"] == "http://127.0.0.1:8765/announcements/SCH-2026-07"

    # v3_empty: returns [] cleanly without exception
    empty_logs, empty_log_cb = _make_log_collector()
    empty_records = extract_fixture_announcements(
        store.open_reader(bundles["v3_empty"]), empty_log_cb
    )
    assert empty_records == []
    assert empty_logs

    # v3_layout: raises ValueError (missing <section id="announcements-list">)
    layout_logs, layout_log_cb = _make_log_collector()
    with pytest.raises(ValueError, match="announcements-list"):
        extract_fixture_announcements(store.open_reader(bundles["v3_layout"]), layout_log_cb)
    assert any(level == "error" for level, _ in layout_logs)

    # v3_keydrift: 6 valid records with LEGACY-01..06 IDs and identical titles/stipends/deadlines
    _, keydrift_log_cb = _make_log_collector()
    keydrift_records = extract_fixture_announcements(
        store.open_reader(bundles["v3_keydrift"]), keydrift_log_cb
    )
    kd_validated, kd_fill_rate, kd_errors = validate_record_batch(
        keydrift_records, spec.record_schema, spec.record_key
    )
    assert kd_errors == []
    assert len(kd_validated) == 6
    assert kd_fill_rate == pytest.approx(1.0)
    assert [key for key, _ in kd_validated] == [f"LEGACY-0{i}" for i in range(1, 7)]
    for v1_rec, kd_rec in zip(v1_records, keydrift_records, strict=True):
        assert kd_rec["title"] == v1_rec["title"]
        assert kd_rec["deadline"] == v1_rec["deadline"]
        assert kd_rec["stipend"] == v1_rec["stipend"]
        assert kd_rec["views_text"] == v1_rec["views_text"]
        assert kd_rec["url"] == f"http://127.0.0.1:8765/announcements/{kd_rec['id']}"

    # bulk_rotation: 6 valid records with AUTUMN-01..06 IDs
    _, rotation_log_cb = _make_log_collector()
    rotation_records = extract_fixture_announcements(
        store.open_reader(bundles["bulk_rotation"]), rotation_log_cb
    )
    rot_validated, rot_fill_rate, rot_errors = validate_record_batch(
        rotation_records, spec.record_schema, spec.record_key
    )
    assert rot_errors == []
    assert len(rot_validated) == 6
    assert rot_fill_rate == pytest.approx(1.0)
    assert [key for key, _ in rot_validated] == [f"AUTUMN-0{i}" for i in range(1, 7)]
    for record in rotation_records:
        assert record["url"] == f"http://127.0.0.1:8765/announcements/{record['id']}"


def test_url_resolution_relative_nested_and_absolute_hrefs() -> None:
    """Resolve root-relative, nested-relative, query-relative, and absolute hrefs via urljoin."""
    html_text = _wrap_cards(
        _card_html(
            data_id="ID-1",
            title="Root Relative",
            href="/grants/ID-1",
            deadline="2026-10-01",
            stipend="1000",
        ),
        _card_html(
            data_id="ID-2",
            title="Nested Relative",
            href="items/ID-2",
            deadline="2026-10-02",
            stipend="2000",
        ),
        _card_html(
            data_id="ID-3",
            title="Query Relative",
            href="?award=ID-3",
            deadline="2026-10-03",
            stipend="3000",
        ),
        _card_html(
            data_id="ID-4",
            title="Absolute",
            href="https://cdn.example.org/awards/ID-4",
            deadline="2026-10-04",
            stipend="4000",
        ),
    )
    reader = _in_memory_reader(html_text, url="https://portal.example.edu/scholarships/index.html")
    _, log_cb = _make_log_collector()

    records = extract_fixture_announcements(reader, log_cb)
    schema = build_fixture_announcements_schema()
    validated, fill_rate, errors = validate_record_batch(records, schema, ["id"])

    assert errors == []
    assert len(validated) == 4
    assert fill_rate == pytest.approx(1.0)
    assert [r["url"] for r in records] == [
        "https://portal.example.edu/grants/ID-1",
        "https://portal.example.edu/scholarships/items/ID-2",
        "https://portal.example.edu/scholarships/index.html?award=ID-3",
        "https://cdn.example.org/awards/ID-4",
    ]


@pytest.mark.parametrize(
    "bad_href",
    [
        "javascript:alert(1)",
        "mailto:scholarships@example.org",
        "ftp://files.example.org/grants/1",
        "data:text/html,hello",
    ],
)
def test_non_http_href_rejected_with_value_error(bad_href: str) -> None:
    """Resolved non-http(s) URLs must fail with ValueError."""
    html_text = _wrap_cards(_card_html(data_id="BAD-URL", title="Bad Link", href=bad_href))
    reader = _in_memory_reader(html_text)
    _, log_cb = _make_log_collector()

    with pytest.raises(ValueError, match="url"):
        extract_fixture_announcements(reader, log_cb)


def test_optional_views_text_missing_or_blank_succeeds() -> None:
    """Missing or blank optional views_text emits None and passes validate_record_batch."""
    html_text = _wrap_cards(
        _card_html(data_id="OPT-1", title="No Views Tag", href="/announcements/OPT-1", views=None),
        _card_html(
            data_id="OPT-2",
            title="Blank Views Tag",
            href="/announcements/OPT-2",
            views="   ",
        ),
    )
    reader = _in_memory_reader(html_text)
    _, log_cb = _make_log_collector()

    records = extract_fixture_announcements(reader, log_cb)
    schema = build_fixture_announcements_schema()
    validated, fill_rate, errors = validate_record_batch(records, schema, ["id"])

    assert errors == []
    assert len(validated) == 2
    assert fill_rate == pytest.approx(5 / 6)
    assert records[0]["views_text"] is None
    assert records[1]["views_text"] is None


@pytest.mark.parametrize(
    ("case_name", "html_text"),
    [
        (
            "wrong_container_tag",
            '<html><body><div id="announcements-list"></div></body></html>',
        ),
        ("missing_data_id", _wrap_cards(_card_html(data_id=None))),
        ("blank_data_id", _wrap_cards(_card_html(data_id="   "))),
        ("missing_title_heading", _wrap_cards(_card_html(include_h3=False))),
        ("missing_link", _wrap_cards(_card_html(include_link=False))),
        ("blank_title", _wrap_cards(_card_html(title="   "))),
        ("missing_href", _wrap_cards(_card_html(href=None))),
        ("blank_href", _wrap_cards(_card_html(href="   "))),
        ("missing_deadline", _wrap_cards(_card_html(deadline=None))),
        ("blank_deadline", _wrap_cards(_card_html(deadline="   "))),
        ("missing_stipend", _wrap_cards(_card_html(stipend=None))),
        ("blank_stipend", _wrap_cards(_card_html(stipend="   "))),
        ("stipend_with_commas", _wrap_cards(_card_html(stipend="2,200"))),
        ("stipend_with_currency", _wrap_cards(_card_html(stipend="$2200"))),
        ("stipend_float", _wrap_cards(_card_html(stipend="2200.50"))),
        ("stipend_python_underscore", _wrap_cards(_card_html(stipend="2_200"))),
        ("stipend_non_numeric", _wrap_cards(_card_html(stipend="TBD"))),
        ("stipend_unicode_digits", _wrap_cards(_card_html(stipend="٢٢٠٠"))),
        ("stipend_plus_prefix", _wrap_cards(_card_html(stipend="+2200"))),
    ],
)
def test_missing_or_malformed_required_fields_raise_value_error(
    case_name: str, html_text: str
) -> None:
    """Missing container, missing required fields, and non-integer stipends raise ValueError."""
    reader = _in_memory_reader(html_text)
    _, log_cb = _make_log_collector()

    with pytest.raises(ValueError):
        extract_fixture_announcements(reader, log_cb)


def test_multi_document_bundle_and_strict_reader_usage() -> None:
    """Read strictly via reader.read_text(doc) across multi-document bundles with no disk files."""
    page1_html = _wrap_cards(
        _card_html(
            data_id="P1-01",
            title="Page One Grant",
            href="/page1/P1-01",
            deadline="2026-11-01",
            stipend="1100",
            views="11 views",
        )
    ).encode("utf-8")
    page2_html = _wrap_cards(
        _card_html(
            data_id="P2-01",
            title="Page Two Grant",
            href="detail/P2-01",
            deadline="2026-11-02",
            stipend="2200",
            views="22 views",
        )
    ).encode("utf-8")

    bundle = SnapshotBundle(
        bundle_id="bnd_multi_01",
        source_id="src_multi",
        fetched_at=_FETCHED_AT,
        documents=[
            SnapshotDoc(
                url="https://alpha.example.org/announcements",
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=hashlib.sha256(page1_html).hexdigest(),
                raw_bytes_path="virtual/doc_000.bin",
            ),
            SnapshotDoc(
                url="https://beta.example.org/list/page2.html",
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=hashlib.sha256(page2_html).hexdigest(),
                raw_bytes_path="virtual/doc_001.bin",
            ),
        ],
    )
    loaded_paths: list[str] = []
    payloads = {
        "virtual/doc_000.bin": page1_html,
        "virtual/doc_001.bin": page2_html,
    }

    def _loader(rel_path: str) -> bytes:
        loaded_paths.append(rel_path)
        return payloads[rel_path]

    reader = SnapshotReader(bundle=bundle, bytes_loader=_loader)
    _, log_cb = _make_log_collector()

    records = extract_fixture_announcements(reader, log_cb)
    assert loaded_paths == ["virtual/doc_000.bin", "virtual/doc_001.bin"]
    assert [r["id"] for r in records] == ["P1-01", "P2-01"]
    assert [r["url"] for r in records] == [
        "https://alpha.example.org/page1/P1-01",
        "https://beta.example.org/list/detail/P2-01",
    ]

    with pytest.raises(TypeError, match="SnapshotReader"):
        extract_fixture_announcements("not-a-reader", log_cb)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="log"):
        extract_fixture_announcements(reader, "not-callable")  # type: ignore[arg-type]


async def test_default_builtin_registry_and_runner_integration(tmp_path: Path) -> None:
    """Default registry is fresh per call and executes end-to-end inside BuiltinExtractorRunner."""
    registry_a = create_default_builtin_registry()
    registry_b = create_default_builtin_registry()
    assert isinstance(registry_a, BuiltinExtractorRegistry)
    assert registry_a is not registry_b
    assert FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID in registry_a
    assert registry_a.get(FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID) is extract_fixture_announcements

    # Mutating one registry must not affect another default registry instance.
    registry_a.register("custom_temp_v1", lambda _reader, _log: [])
    assert "custom_temp_v1" not in registry_b

    store = SnapshotStore(tmp_path / "snapshots")
    runner = BuiltinExtractorRunner(registry_b, store.open_reader)
    spec = build_fixture_announcements_spec(_SEED_URL)

    # v1 via BuiltinExtractorRunner -> ok + 6 validated records
    v1_bundle = _save_html_bundle(store, html_text=render_fixture_html("v1"), bundle_id="bnd_v1")
    v1_result = await runner.run(
        SandboxRequest(run_id="run_v1", extractor=spec.extractor, snapshot=v1_bundle)
    )
    assert v1_result.status == "ok"
    assert v1_result.exit_code == 0
    assert v1_result.stderr_tail == ""
    assert v1_result.logs
    validated, fill_rate, errors = validate_record_batch(
        v1_result.records, spec.record_schema, spec.record_key
    )
    assert errors == []
    assert len(validated) == 6
    assert fill_rate == pytest.approx(1.0)

    # v3_empty via BuiltinExtractorRunner -> ok + []
    empty_bundle = _save_html_bundle(
        store, html_text=render_fixture_html("v3_empty"), bundle_id="bnd_empty"
    )
    empty_result = await runner.run(
        SandboxRequest(run_id="run_empty", extractor=spec.extractor, snapshot=empty_bundle)
    )
    assert empty_result.status == "ok"
    assert empty_result.exit_code == 0
    assert empty_result.records == []

    # v3_layout via BuiltinExtractorRunner -> extractor_error with traceback
    layout_bundle = _save_html_bundle(
        store, html_text=render_fixture_html("v3_layout"), bundle_id="bnd_layout"
    )
    layout_result = await runner.run(
        SandboxRequest(run_id="run_layout", extractor=spec.extractor, snapshot=layout_bundle)
    )
    assert layout_result.status == "extractor_error"
    assert layout_result.exit_code == 1
    assert layout_result.records == []
    assert "ValueError" in layout_result.stderr_tail
    assert "announcements-list" in layout_result.stderr_tail


def test_builtin_extractors_import_hygiene_and_bidirectional_import_order() -> None:
    """Production module stays decoupled from forbidden imports, disk IO, and import cycles."""
    module_path = (
        Path(__file__).resolve().parents[1] / "faren" / "sources" / "builtin_extractors.py"
    )
    tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))

    forbidden_prefixes = (
        "faren.api",
        "faren.testing",
        "openai",
        "anthropic",
        "pathlib",
        "os",
        "io",
        "httpx",
        "socket",
        "subprocess",
    )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for prefix in forbidden_prefixes:
                    assert alias.name != prefix and not alias.name.startswith(f"{prefix}."), (
                        f"Forbidden import {alias.name!r} in builtin_extractors.py"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            for prefix in forbidden_prefixes:
                assert node.module != prefix and not node.module.startswith(f"{prefix}."), (
                    f"Forbidden from-import {node.module!r} in builtin_extractors.py"
                )
        elif isinstance(node, ast.Attribute):
            assert node.attr != "raw_bytes_path", (
                "builtin_extractors.py must read via reader.read_text(doc), "
                "never touching raw_bytes_path directly"
            )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"open", "Path"}, (
                f"Direct filesystem call {node.func.id!r} is forbidden in builtin_extractors.py"
            )

    backend_dir = str(Path(__file__).resolve().parents[1])
    for snippet in (
        "import faren.sandbox; import faren.sources",
        "import faren.sources; import faren.sandbox",
        "import faren.sources.builtin_extractors; import faren.sandbox.builtin_runner",
    ):
        proc = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=backend_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Import order failed for {snippet!r}: {proc.stderr}"
