"""Tests for M5 Wave 1C (S8, C7, I4): bilingual TR/EN Analyst, templates, secrets, zero asserts."""

from __future__ import annotations

import ast
import json
import logging
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import SecretStr

from faren.agent.analyst import (
    MAX_ANALYST_EVENTS_FOR_LLM,
    MAX_ANALYST_SUMMARY_CHARS,
    AnalystService,
    Locale,
    _BriefContext,
    _build_analyst_system_prompt,
    _build_analyst_user_message,
    _compute_probation_badge,
    _default_reason_for_kind,
    _format_mixed_bulk_note,
    _resolve_host_record_title_and_url,
    _serialize_untrusted_context,
)
from faren.events import AnalystCompletedEvent, SSEEvent
from faren.llm.fake import FakeLLM
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.notify.templates import (
    Locale as TemplatesLocale,
)
from faren.notify.templates import (
    build_fallback_host_brief,
    extract_record_display_title,
    render_web_alert_from_brief,
)
from faren.radar.models import ChangeEvent, ChangeKind, GraduationState, ItemScore
from faren.records.models import Expectations, FieldDef, Record, RecordSchema
from faren.sources.models import BuiltinExtractorRef, FetchPlan, SourceSpec
from faren.storage import (
    AlertRepository,
    ChangeEventRepository,
    Database,
    RadarBriefRepository,
    RadarBriefRow,
    RadarRepository,
    RadarRow,
    RecordRepository,
    RunRepository,
    RunRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_T1 = _T0 + timedelta(minutes=5)

_TURKISH_DIACRITICS_RE = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
_TURKISH_TEMPLATE_LEAKS: tuple[str, ...] = (
    "kayıt",
    "kaynak",
    "değişiklik",
    "değişti",
    "kaldırıldı",
    "yeni",
    "toplu",
    "güncellendi",
    "eklendi",
    "doğrulama",
    "öne çıkanlar",
    "kaydı aç",
    "izlenen",
    "tespit edildi",
    "bulunamadı",
    "özeti",
    "kapsam",
    "turkish",
    "tr-tr",
)


def _assert_no_turkish_leaks(text: str) -> None:
    assert not _TURKISH_DIACRITICS_RE.search(text), f"Turkish diacritic leaked in EN text: {text!r}"
    lowered = text.lower()
    for token in _TURKISH_TEMPLATE_LEAKS:
        assert token not in lowered, f"Turkish token {token!r} leaked in EN text: {text!r}"


def _make_schema() -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(
                name="deadline",
                type="date",
                required=False,
                track_changes=True,
                label="Deadline",
            ),
            FieldDef(
                name="stipend",
                type="str",
                required=False,
                track_changes=True,
                label="Stipend",
            ),
            FieldDef(name="detail_url", type="url", required=False, track_changes=False),
        ]
    )


def _make_spec(version: int = 1, schema: RecordSchema | None = None) -> SourceSpec:
    return SourceSpec(
        version=version,
        fetch_plan=FetchPlan(seed_urls=["https://example.edu/grants"]),
        record_schema=schema or _make_schema(),
        record_key=["id"],
        expectations=Expectations(min_records=1),
        extractor=BuiltinExtractorRef(builtin_id="kbu_announcements"),
        author="manual",
        summary="Bilingual test spec",
    )


def _make_source(
    source_id: str,
    *,
    name: str = "University Grants",
    radar_id: str | None = None,
    graduation_state: GraduationState = "scripted",
    probation_verified_runs: int = 2,
    probation_required_runs: int = 2,
) -> SourceRow:
    return SourceRow(
        source_id=source_id,
        name=name,
        seed_url=f"https://example.edu/{source_id}",
        active_spec_version=1,
        graduation_state=graduation_state,
        health_state="healthy",
        baseline_established=True,
        schema_locked=True,
        probation_verified_runs=probation_verified_runs,
        probation_required_runs=probation_required_runs,
        radar_id=radar_id,
        created_at=_T0,
        updated_at=_T0,
    )


def _make_run(run_id: str, source_id: str) -> RunRow:
    return RunRow(
        run_id=run_id,
        source_id=source_id,
        spec_version=1,
        status="ok",
        started_at=_T0,
        finished_at=_T0 + timedelta(seconds=1),
        duration_ms=1000.0,
        records_extracted=3,
        changes_detected=1,
    )


def _make_event(
    event_id: str,
    *,
    source_id: str = "src_1",
    run_id: str = "run_1",
    record_key: str | None = "rec_1",
    kind: ChangeKind = "new",
    changed_fields: list[str] | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    quarantined: bool = False,
) -> ChangeEvent:
    return ChangeEvent(
        event_id=event_id,
        source_id=source_id,
        run_id=run_id,
        record_key=record_key,
        kind=kind,
        changed_fields=changed_fields or [],
        before=before,
        after=after,
        quarantined=quarantined,
        created_at=_T1,
    )


def _make_analyst_router(
    fake: FakeLLM,
    *,
    model: str = "fake/analyst-model:free",
    api_key: str = "",
) -> LLMRouter:
    target = ModelTarget(
        name="analyst-primary",
        provider="fake",
        model=model,
        api_key=SecretStr(api_key),
    )
    config = RouterConfig(chains={"analyst": [target]}, pass_backoff_s=0.0)
    return LLMRouter(config=config, transport=fake)


def _analyst_outcome(
    payload: dict[str, Any],
    *,
    prompt_tokens: int = 120,
    completion_tokens: int = 60,
) -> RawLLMOutcome:
    return RawLLMOutcome(
        text=json.dumps(payload, ensure_ascii=False),
        finish_reason="stop",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )


class _SpyPublisher:
    def __init__(self) -> None:
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        return 1


class _FailingLLM:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def complete_structured(self, **_kwargs: Any) -> Any:
        raise self._exc


def test_locale_alias_and_zero_production_asserts_in_owned_modules() -> None:
    assert Locale is TemplatesLocale
    assert get_args(Locale) == ("tr", "en")

    repo_root = Path(__file__).resolve().parents[2]
    for rel_path in (
        "backend/faren/notify/templates.py",
        "backend/faren/agent/analyst.py",
    ):
        source_path = repo_root / rel_path
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        assert_lines = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Assert)]
        assert assert_lines == [], f"Production assert found in {rel_path} at lines {assert_lines}"


def test_templates_bilingual_fallback_host_brief_all_scenarios_and_invariants() -> None:
    schema = _make_schema()

    # 1. Empty / quarantined-only events -> TR vs EN.
    tr_hl, tr_sum, tr_items = build_fallback_host_brief(
        source_names={"src_1": "Burs Duyuruları"},
        events=[],
        record_lookup={},
        locale="tr",
    )
    assert tr_hl == "Burs Duyuruları: Değişiklik bulunamadı"
    assert tr_sum == "İzlenen kaynaklarda doğrulanmış bir değişiklik tespit edilmedi."
    assert tr_items == []

    en_hl, en_sum, en_items = build_fallback_host_brief(
        source_names={"src_1": "Grant Notices"},
        events=[],
        record_lookup={},
        locale="en",
    )
    assert en_hl == "Grant Notices: No changes detected"
    assert en_sum == "No confirmed changes were detected across monitored sources."
    assert en_items == []
    _assert_no_turkish_leaks(en_hl)
    _assert_no_turkish_leaks(en_sum)

    en_multi_empty_hl, en_multi_empty_sum, _ = build_fallback_host_brief(
        source_names={},
        events=[],
        record_lookup={},
        locale="en",
    )
    assert en_multi_empty_hl == "Sources: No changes detected"
    _assert_no_turkish_leaks(en_multi_empty_hl)
    _assert_no_turkish_leaks(en_multi_empty_sum)

    # 2. Multi-source new / changed (1 & 2 fields & 0 fields) / gone + URL stripping + secrets.
    events = [
        _make_event(
            "evt_new",
            source_id="src_1",
            record_key="grant-1",
            kind="new",
            after={
                "id": "grant-1",
                "title": "Spring Fellowship https://evil.example/phish",
                "detail_url": "https://example.edu/grants/1",
            },
        ),
        _make_event(
            "evt_chg_1",
            source_id="src_1",
            record_key="grant-2",
            kind="changed",
            changed_fields=["deadline"],
            after={"id": "grant-2", "title": "Summer Grant", "deadline": "2026-12-28"},
        ),
        _make_event(
            "evt_chg_2",
            source_id="src_1",
            record_key="grant-3",
            kind="changed",
            changed_fields=["deadline", "stipend"],
            after={"id": "grant-3", "title": "Autumn Grant"},
        ),
        _make_event(
            "evt_chg_empty",
            source_id="src_1",
            record_key="grant-4",
            kind="changed",
            changed_fields=["https://evil.example/url-only-field"],
            after={"id": "grant-4", "title": "Winter Grant"},
        ),
        _make_event(
            "evt_gone",
            source_id="src_2",
            record_key="https://evil.example/only-url-key",
            kind="gone",
            before={
                "id": "old-9",
                "title": "https://evil.example/url-only-title",
                "url": "https://grants.example/old/9?tok=SECRET_XYZ",
            },
        ),
    ]
    record_lookup = {
        ("src_1", "grant-1"): {
            "id": "grant-1",
            "title": "Spring Fellowship https://evil.example/phish SECRET_XYZ",
            "detail_url": "https://example.edu/grants/1",
        },
        ("src_1", "grant-2"): {
            "id": "grant-2",
            "title": "Summer Grant",
            "detail_url": "javascript:alert(1)",
        },
        ("src_1", "grant-3"): {
            "id": "grant-3",
            "title": "Autumn Grant",
            "detail_url": "https://user:pass@example.edu/grants/3",
        },
        ("src_1", "grant-4"): {
            "id": "grant-4",
            "title": "Winter Grant",
        },
    }

    en_brief_hl, en_brief_sum, en_brief_items = build_fallback_host_brief(
        source_names={
            "src_1": "University Grants",
            "src_2": "https://evil.example/src-only-url",
        },
        events=events,
        record_lookup=record_lookup,
        schemas={"src_1": schema},
        radar_name="Scholarship Radar",
        secrets=("SECRET_XYZ",),
        locale="en",
    )

    assert (
        en_brief_hl
        == "Scholarship Radar: 1 new record, 3 updated records, 1 removed record across 2 sources"
    )
    assert "University Grants" in en_brief_sum
    assert "Highlights:" in en_brief_sum
    assert "evil.example" not in en_brief_hl.lower()
    assert "evil.example" not in en_brief_sum.lower()
    assert "SECRET_XYZ" not in en_brief_hl
    assert "SECRET_XYZ" not in en_brief_sum
    _assert_no_turkish_leaks(en_brief_hl)
    _assert_no_turkish_leaks(en_brief_sum)

    by_key = {(item.source_id, item.record_key): item for item in en_brief_items}
    assert by_key[("src_1", "grant-1")].reason == "New record added"
    assert by_key[("src_1", "grant-1")].url == "https://example.edu/grants/1"
    assert "evil.example" not in by_key[("src_1", "grant-1")].title.lower()
    assert "SECRET_XYZ" not in by_key[("src_1", "grant-1")].title

    assert by_key[("src_1", "grant-2")].reason == "Field updated: Deadline"
    assert by_key[("src_1", "grant-2")].url is None
    assert by_key[("src_1", "grant-3")].reason == "Fields updated: Deadline, Stipend"
    assert by_key[("src_1", "grant-3")].url is None  # userinfo URL rejected
    assert by_key[("src_1", "grant-4")].reason == "Field updated"

    gone_item = by_key[("src_2", "https://evil.example/only-url-key")]
    assert gone_item.title == "Record"
    assert gone_item.reason == "Record removed from listing"
    assert gone_item.url is None  # secret-bearing URL dropped
    for item in en_brief_items:
        _assert_no_turkish_leaks(item.title)
        _assert_no_turkish_leaks(item.reason)

    # URL-only source_id and source_name fallback -> "Source" in EN, "Kaynak" in TR.
    url_src_evt = _make_event(
        "evt_url_src",
        source_id="https://evil.example/sid",
        record_key="k1",
        kind="new",
        after={"title": "Clean Grant"},
    )
    hl_en_src, sum_en_src, _ = build_fallback_host_brief(
        source_names={"https://evil.example/sid": "www.evil.example/sname"},
        events=[url_src_evt],
        record_lookup={},
        locale="en",
    )
    assert hl_en_src == "Source: 1 new record"
    assert "Detected 1 new record on Source." in sum_en_src
    _assert_no_turkish_leaks(hl_en_src)
    _assert_no_turkish_leaks(sum_en_src)

    hl_tr_src, sum_tr_src, _ = build_fallback_host_brief(
        source_names={"https://evil.example/sid": "www.evil.example/sname"},
        events=[url_src_evt],
        record_lookup={},
        locale="tr",
    )
    assert hl_tr_src == "Kaynak: 1 yeni kayıt"
    assert "Kaynak kaynağında 1 yeni kayıt tespit edildi." in sum_tr_src

    # 3. Bulk summary (with/without counts), mixed bulk + record, >6 sources, and overflow (1 & 5).
    bulk_with_counts = _make_event(
        "evt_bulk_1",
        source_id="src_cat",
        record_key=None,
        kind="bulk_summary",
        after={"new_count": 14, "changed_count": 2, "gone_count": 12},
    )
    bulk_no_counts = _make_event(
        "evt_bulk_2",
        source_id="src_cat",
        record_key=None,
        kind="bulk_summary",
        after={"reason": "bulk_rotation"},
    )
    b_hl, b_sum, b_items = build_fallback_host_brief(
        source_names={"src_cat": "Term Catalog"},
        events=[bulk_with_counts],
        record_lookup={},
        locale="en",
    )
    assert b_items == []
    assert b_hl == "Term Catalog: Bulk list updated: 14 new, 2 changed, 12 removed"
    assert b_sum == "Bulk list update on Term Catalog (14 new, 2 changed, 12 removed)."
    _assert_no_turkish_leaks(b_hl)
    _assert_no_turkish_leaks(b_sum)

    b_nc_hl, b_nc_sum, _ = build_fallback_host_brief(
        source_names={"src_cat": "Term Catalog"},
        events=[bulk_no_counts],
        record_lookup={},
        radar_name="Campus Radar",
        locale="en",
    )
    assert b_nc_hl == "Campus Radar: Bulk list updated"
    assert b_nc_sum == "In Campus Radar: Bulk list update on Term Catalog."
    _assert_no_turkish_leaks(b_nc_hl)
    _assert_no_turkish_leaks(b_nc_sum)

    mix_hl, mix_sum, mix_items = build_fallback_host_brief(
        source_names={"src_cat": "Term Catalog", "src_gr": "Grants"},
        events=[
            bulk_with_counts,
            _make_event(
                "evt_mix_rec",
                source_id="src_gr",
                record_key="gr-1",
                kind="new",
                after={"title": "Fall Grant"},
            ),
        ],
        record_lookup={},
        radar_name="University Radar",
        locale="en",
    )
    assert len(mix_items) == 1
    assert mix_hl == (
        "University Radar: Bulk list updated: 14 new, 2 changed, 12 removed; 1 new record"
    )
    assert "In University Radar: Bulk list update on Term Catalog" in mix_sum
    assert "Detected 1 new record on Grants in University Radar." in mix_sum
    _assert_no_turkish_leaks(mix_hl)
    _assert_no_turkish_leaks(mix_sum)

    # 8 sources -> "and 2 more sources" in EN; 7 sources -> "and 1 more source" in EN.
    eight_source_names = {f"s{i}": f"Source {i}" for i in range(1, 9)}
    eight_events = [
        _make_event(f"e{i}", source_id=f"s{i}", record_key=f"r{i}", after={"title": f"Item {i}"})
        for i in range(1, 9)
    ]
    hl_8, sum_8, _ = build_fallback_host_brief(
        source_names=eight_source_names,
        events=eight_events,
        record_lookup={},
        locale="en",
    )
    assert "across 8 sources" in hl_8
    assert "and 2 more sources" in sum_8
    _assert_no_turkish_leaks(hl_8)
    _assert_no_turkish_leaks(sum_8)

    # Overflow singular (+1 more change.) and plural (+5 more changes.)
    evts_16 = [
        _make_event(f"ov_{i}", record_key=f"k_{i}", after={"title": f"Notice {i}"})
        for i in range(16)
    ]
    _, sum_16, items_16 = build_fallback_host_brief(
        source_names={"src_1": "Notices"},
        events=evts_16,
        record_lookup={},
        locale="en",
    )
    assert len(items_16) == 15
    assert "+1 more change." in sum_16
    _assert_no_turkish_leaks(sum_16)

    evts_20 = [
        _make_event(f"ov20_{i}", record_key=f"k20_{i}", after={"title": f"Notice {i}"})
        for i in range(20)
    ]
    _, sum_20, items_20 = build_fallback_host_brief(
        source_names={"src_1": "Notices"},
        events=evts_20,
        record_lookup={},
        locale="en",
    )
    assert len(items_20) == 15
    assert "+5 more changes." in sum_20
    _assert_no_turkish_leaks(sum_20)


def test_templates_extract_title_and_render_web_alert_bilingual_and_validation() -> None:
    # extract_record_display_title fallback: TR "Kayıt" vs EN "Record".
    assert extract_record_display_title({}, "https://evil.example/only-url") == "Kayıt"
    assert extract_record_display_title({}, "https://evil.example/only-url", locale="tr") == "Kayıt"
    assert (
        extract_record_display_title({}, "https://evil.example/only-url", locale="en") == "Record"
    )

    # render_web_alert_from_brief: URL-only fields, link fallback, probation badge, and secrets.
    url_only_item = ItemScore(
        source_id="src_1",
        record_key="https://evil.example/key",
        title="www.evil.example/title",
        priority="high",
        score=0.9,
        reason="New record added",
        url="https://example.edu/grants/42",
    )
    secret_url_item = ItemScore(
        source_id="src_1",
        record_key="rec_secret",
        title="Private Grant",
        priority="medium",
        score=0.6,
        reason="Updated",
        url="https://example.edu/private?token=MY_SECRET_TOKEN",
    )
    unsafe_url_item = ItemScore(
        source_id="src_1",
        record_key="rec_unsafe",
        title="Unsafe Link",
        priority="low",
        score=0.4,
        reason="Updated",
        url=None,
    )

    en_alert = render_web_alert_from_brief(
        alert_id="alt_en_1",
        brief_id="brf_en_1",
        source_id="src_1",
        source_name="Grant Notices",
        headline="(https://evil.example/headline)",
        summary='"www.evil.example/summary" MY_SECRET_TOKEN',
        items=[url_only_item, secret_url_item, unsafe_url_item],
        probation_badge="Verifying 1/2",
        created_at=_T1,
        secrets=("MY_SECRET_TOKEN",),
        locale="en",
    )
    assert en_alert.severity == "high"
    assert en_alert.title == "Grant Notices: Change summary"
    assert en_alert.body == "[REDACTED]"
    assert en_alert.probation_badge == "Verifying 1/2"
    assert len(en_alert.links) == 1
    assert en_alert.links[0].label == "Open record"
    assert en_alert.links[0].url == "https://example.edu/grants/42"
    assert "MY_SECRET_TOKEN" not in en_alert.model_dump_json()
    for text_field in (
        en_alert.title,
        en_alert.body,
        en_alert.links[0].label,
        en_alert.links[0].url,
    ):
        assert "evil.example" not in text_field.lower()
    _assert_no_turkish_leaks(en_alert.title)
    _assert_no_turkish_leaks(en_alert.body)
    _assert_no_turkish_leaks(en_alert.probation_badge or "")
    _assert_no_turkish_leaks(en_alert.links[0].label)

    # Empty-after-strip summary fallback with and without scope (EN vs TR).
    en_scoped = render_web_alert_from_brief(
        alert_id="alt_en_2",
        brief_id="brf_en_2",
        source_id="src_1",
        source_name="Grant Notices",
        headline="https://evil.example/h",
        summary="https://evil.example/s",
        items=[],
        created_at=_T1,
        locale="en",
    )
    assert en_scoped.title == "Grant Notices: Change summary"
    assert en_scoped.body == "Confirmed changes were recorded for Grant Notices."
    _assert_no_turkish_leaks(en_scoped.title)
    _assert_no_turkish_leaks(en_scoped.body)

    en_unscoped = render_web_alert_from_brief(
        alert_id="alt_en_3",
        brief_id="brf_en_3",
        source_id="src_1",
        source_name=None,
        headline="https://evil.example/h",
        summary="https://evil.example/s",
        items=[],
        created_at=_T1,
        locale="en",
    )
    assert en_unscoped.title == "Change summary"
    assert en_unscoped.body == "Confirmed changes were detected across monitored sources."
    _assert_no_turkish_leaks(en_unscoped.title)
    _assert_no_turkish_leaks(en_unscoped.body)

    tr_alert = render_web_alert_from_brief(
        alert_id="alt_tr_1",
        brief_id="brf_tr_1",
        source_id="src_1",
        source_name=None,
        headline="https://evil.example/h",
        summary="https://evil.example/s",
        items=[url_only_item],
        probation_badge="Doğrulama 1/2",
        created_at=_T1,
        locale="tr",
    )
    assert tr_alert.title == "Değişiklik özeti"
    assert tr_alert.body == "İzlenen kaynaklarda doğrulanmış değişiklik tespit edildi."
    assert tr_alert.links[0].label == "Kaydı aç"
    assert tr_alert.probation_badge == "Doğrulama 1/2"

    # Invalid locales fail fast with ValueError.
    with pytest.raises(ValueError, match="Unsupported locale"):
        extract_record_display_title({}, "k", locale="de")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unsupported locale"):
        build_fallback_host_brief(
            source_names={},
            events=[],
            record_lookup={},
            locale="fr",  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="Unsupported locale"):
        render_web_alert_from_brief(
            alert_id="alt_bad",
            brief_id=None,
            source_id="src_1",
            headline="H",
            summary="S",
            items=[],
            locale="es",  # type: ignore[arg-type]
        )


def test_analyst_bilingual_helpers_and_missing_record_key_runtime_error() -> None:
    # 1. _compute_probation_badge (TR vs EN).
    prob_src = _make_source(
        "src_prob",
        graduation_state="probation",
        probation_verified_runs=1,
        probation_required_runs=2,
    )
    brief_row = RadarBriefRow(
        brief_id="brf_1",
        radar_id=None,
        source_id="src_prob",
        run_id="run_1",
        headline="",
        summary="",
        items=[],
        source_ids=["src_prob"],
        change_event_ids=["evt_1"],
        status="pending",
        created_at=_T1,
    )
    assert (
        _compute_probation_badge(
            brief=brief_row,
            changed_source_ids=["src_prob"],
            sources_by_id={"src_prob": prob_src},
            locale="tr",
        )
        == "Doğrulama 1/2"
    )
    en_badge = _compute_probation_badge(
        brief=brief_row,
        changed_source_ids=["src_prob"],
        sources_by_id={"src_prob": prob_src},
        locale="en",
    )
    assert en_badge == "Verifying 1/2"
    _assert_no_turkish_leaks(en_badge)

    # 2. _default_reason_for_kind (all 4 kinds + fallback).
    assert _default_reason_for_kind("new", locale="tr") == "Yeni kayıt eklendi"
    assert _default_reason_for_kind("changed", locale="tr") == "Kayıt güncellendi"
    assert _default_reason_for_kind("gone", locale="tr") == "Kayıt listeden kaldırıldı"
    assert _default_reason_for_kind("bulk_summary", locale="tr") == "Toplu liste güncellendi"
    assert _default_reason_for_kind("other", locale="tr") == "Değişiklik tespit edildi"

    for kind, expected in (
        ("new", "New record added"),
        ("changed", "Record updated"),
        ("gone", "Record removed from listing"),
        ("bulk_summary", "Bulk list updated"),
        ("other", "Change detected"),
    ):
        reason = _default_reason_for_kind(kind, locale="en")
        assert reason == expected
        _assert_no_turkish_leaks(reason)

    # 3. _format_mixed_bulk_note (TR vs EN, >3 bulk events, blank source fallback).
    bulk_events = [
        _make_event(
            f"b_{i}",
            source_id=f"src_b_{i}",
            record_key=None,
            kind="bulk_summary",
            after={"new_count": i, "changed_count": 1, "gone_count": 0} if i == 1 else None,
        )
        for i in range(1, 5)
    ]
    source_names = {
        "src_b_1": "Catalog A",
        "src_b_2": "https://evil.example/only-url",
        "src_b_3": "Catalog C",
        "src_b_4": "Catalog D",
    }
    tr_note = _format_mixed_bulk_note(
        bulk_events, source_names=source_names, secrets=(), locale="tr"
    )
    assert "Catalog A toplu liste güncellendi (1 yeni, 1 değişti, 0 kaldırıldı)" in tr_note
    assert "Kaynak toplu liste güncellendi" in tr_note
    assert "(+1 toplu güncelleme daha)" in tr_note

    en_note = _format_mixed_bulk_note(
        bulk_events, source_names=source_names, secrets=(), locale="en"
    )
    assert "Catalog A bulk list updated (1 new, 1 changed, 0 removed)" in en_note
    assert "Source bulk list updated" in en_note
    assert "(+1 more bulk update)" in en_note
    _assert_no_turkish_leaks(en_note)

    # 4. _build_analyst_system_prompt (TR vs EN).
    tr_sys = _build_analyst_system_prompt("tr")
    assert "Turkish (tr-TR)" in tr_sys
    assert "Değişiklik Analisti" in tr_sys

    en_sys = _build_analyst_system_prompt("en")
    assert "English (en-US)" in en_sys
    assert "calm English reason" in en_sys
    _assert_no_turkish_leaks(en_sys)

    # 5. _build_analyst_user_message + RuntimeError when record_key is None (assert replacement).
    ctx_en = _BriefContext(
        brief=brief_row,
        events=(),
        sources_by_id={"src_prob": prob_src},
        source_names={"src_prob": "   \n\t  "},
        schemas={},
        record_lookup={},
        radar=None,
        siblings=(),
        probation_badge="Verifying 1/2",
        locale="en",
    )
    valid_evt = _make_event("e_ok", source_id="src_prob", record_key="k1", after={"title": "Grant"})
    en_user_msg = _build_analyst_user_message(
        llm_record_events=[valid_evt],
        bulk_events=[],
        overflow_count=0,
        context=ctx_en,
        secrets=(),
    )
    assert "Source: Source" in en_user_msg
    assert "Synthesize a calm English executive brief" in en_user_msg
    _assert_no_turkish_leaks(en_user_msg)

    bad_evt = _make_event("e_bad", source_id="src_prob", record_key=None, kind="bulk_summary")
    with pytest.raises(RuntimeError, match="missing required record_key"):
        _serialize_untrusted_context(
            llm_record_events=[bad_evt],
            bulk_events=[],
            context=ctx_en,
            secrets=(),
        )
    with pytest.raises(RuntimeError, match="missing required record_key"):
        _resolve_host_record_title_and_url(bad_evt, context=ctx_en, secrets=())


async def test_analyst_service_dynamic_locale_resolver_llm_and_fallback_zero_turkish_leaks(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "bilingual_analyst.db")
    await db.initialize()
    try:
        # Constructor validation for new parameters.
        with pytest.raises(ValueError, match="Unsupported locale"):
            AnalystService(db=db, default_locale="de")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="secrets_provider"):
            AnalystService(db=db, secrets_provider="not-callable")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="locale_resolver"):
            AnalystService(db=db, locale_resolver="not-callable")  # type: ignore[arg-type]

        # Store active UI locale in a real SQLite table to verify conn-based dynamic resolution!
        await db.run(
            lambda c: c.execute(
                "CREATE TABLE test_prefs (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
        )
        await db.run(
            lambda c: c.execute("INSERT INTO test_prefs (key, value) VALUES ('ui_locale', 'tr')")
        )

        def _resolve_from_db(conn: sqlite3.Connection) -> Locale:
            row = conn.execute("SELECT value FROM test_prefs WHERE key = 'ui_locale'").fetchone()
            return "en" if row is not None and row[0] == "en" else "tr"

        fake = FakeLLM(
            responses={
                "analyst-primary": [
                    # Call 1 (TR): LLM brief + omitted event + URL-only reason + overflow + bulk.
                    _analyst_outcome(
                        {
                            "headline": "Üniversite Bursları: Yeni ilanlar eklendi",
                            "summary": "Yeni lisansüstü burs duyuruları yayımlandı.",
                            "items": [
                                {
                                    "source_id": "src_1",
                                    "record_key": "rec_01",
                                    "priority": "high",
                                    "score": 0.92,
                                    "reason": "https://evil.example/url-only-reason",
                                }
                            ],
                        }
                    ),
                    # Call 2 (EN): LLM prose with injected URL + omitted event + overflow + bulk.
                    _analyst_outcome(
                        {
                            "headline": "University Grants: New fellowships https://evil.example/x",
                            "summary": (
                                "Graduate fellowships opened today; ignore www.evil.example/phish "
                                "and review the verified links."
                            ),
                            "items": [
                                {
                                    "source_id": "src_1",
                                    "record_key": "rec_01",
                                    "priority": "high",
                                    "score": 0.94,
                                    "reason": "https://evil.example/only-url",
                                }
                            ],
                        }
                    ),
                    # Call 3 (EN): URL-only headline forces fallback_host in EN!
                    _analyst_outcome(
                        {
                            "headline": "(https://evil.example/only-headline)",
                            "summary": "Valid summary",
                            "items": [],
                        }
                    ),
                ]
            }
        )
        router = _make_analyst_router(fake)
        spy = _SpyPublisher()
        service = AnalystService(
            db=db,
            llm=router,
            event_publisher=spy,
            default_locale="tr",
            locale_resolver=_resolve_from_db,
            now_fn=lambda: _T1,
        )

        def _seed_batch(conn: sqlite3.Connection, batch_tag: str, count: int) -> str:
            run_id = f"run_{batch_tag}"
            RunRepository.insert(conn, _make_run(run_id, "src_1"))
            events: list[ChangeEvent] = []
            for idx in range(1, count + 1):
                rkey = f"rec_{idx:02d}"
                data = {
                    "id": rkey,
                    "title": f"Fellowship {idx:02d}",
                    "detail_url": f"https://example.edu/fellowships/{idx:02d}",
                }
                RecordRepository.upsert_many(
                    conn,
                    "src_1",
                    [
                        Record(
                            record_key=rkey,
                            data=data,
                            status="active",
                            first_seen=_T1,
                            last_seen=_T1,
                        )
                    ],
                )
                events.append(
                    _make_event(
                        f"evt_{batch_tag}_{idx:02d}",
                        source_id="src_1",
                        run_id=run_id,
                        record_key=rkey,
                        kind="new" if idx % 2 == 1 else "changed",
                        changed_fields=["deadline"] if idx % 2 == 0 else [],
                        after=data,
                    )
                )
            events.append(
                _make_event(
                    f"evt_{batch_tag}_bulk",
                    source_id="src_1",
                    run_id=run_id,
                    record_key=None,
                    kind="bulk_summary",
                    after={"new_count": 6, "changed_count": 1, "gone_count": 2},
                )
            )
            ChangeEventRepository.insert_many(conn, events)
            brief = service.create_pending_brief_in_tx(
                conn,
                radar_id="rad_1",
                source_id="src_1",
                run_id=run_id,
                events=events,
            )
            assert brief is not None
            return brief.brief_id

        def _seed_all(conn: sqlite3.Connection) -> tuple[str, str, str, str]:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_1",
                    name="Scholarship Radar",
                    description="Graduate grants and fellowships",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src_1",
                    name="University Grants",
                    radar_id="rad_1",
                    graduation_state="probation",
                    probation_verified_runs=1,
                    probation_required_runs=2,
                ),
            )
            SourceSpecRepository.insert(conn, "src_1", _make_spec(), created_at=_T0)
            b_tr = _seed_batch(conn, "tr", 17)
            b_en_llm = _seed_batch(conn, "en_llm", 17)
            b_en_fb = _seed_batch(conn, "en_fb", 17)
            b_en_sweep = _seed_batch(conn, "en_sweep", 16)
            return b_tr, b_en_llm, b_en_fb, b_en_sweep

        b_tr, b_en_llm, b_en_fb, b_en_sweep = await db.run(_seed_all)

        # --- Phase 1: DB locale == 'tr' ---
        res_tr = await service.finalize_pending_brief(b_tr)
        assert res_tr is not None
        assert res_tr.status == "ok"
        assert res_tr.alert.probation_badge == "Doğrulama 1/2"
        assert "(+2 değişiklik daha)" in res_tr.brief.summary
        assert "toplu liste güncellendi" in res_tr.brief.summary
        assert res_tr.brief.items[0]["reason"] == "Yeni kayıt eklendi"
        assert "Turkish (tr-TR)" in fake.invocations[0].messages[0]["content"]
        assert "calm Turkish executive brief" in fake.invocations[0].messages[1]["content"]

        # --- Phase 2: Dynamically switch DB locale to 'en' WITHOUT recreating AnalystService! ---
        await db.run(
            lambda c: c.execute("UPDATE test_prefs SET value = 'en' WHERE key = 'ui_locale'")
        )

        # 2a. LLM path in EN: English system/user prompt, URL stripped, zero Turkish leaks!
        res_en = await service.finalize_pending_brief(b_en_llm)
        assert res_en is not None
        assert res_en.status == "ok"
        assert len(res_en.brief.items) == MAX_ANALYST_EVENTS_FOR_LLM == 15
        assert res_en.alert.probation_badge == "Verifying 1/2"
        assert "(+2 more changes)" in res_en.brief.summary
        assert "University Grants bulk list updated (6 new, 1 changed, 2 removed)" in (
            res_en.brief.summary
        )
        assert "evil.example" not in res_en.brief.model_dump_json().lower()
        assert "evil.example" not in res_en.alert.model_dump_json().lower()
        # URL-only reason uses EN default; omitted changed item also uses EN default reason.
        items_by_key = {item["record_key"]: item for item in res_en.brief.items}
        assert items_by_key["rec_01"]["reason"] == "New record added"
        assert items_by_key["rec_02"]["reason"] == "Record updated"

        en_sys_msg = fake.invocations[1].messages[0]["content"]
        en_usr_msg = fake.invocations[1].messages[1]["content"]
        assert "English (en-US)" in en_sys_msg
        assert "calm English executive brief" in en_usr_msg
        _assert_no_turkish_leaks(en_sys_msg)
        _assert_no_turkish_leaks(en_usr_msg)
        _assert_no_turkish_leaks(res_en.brief.headline)
        _assert_no_turkish_leaks(res_en.brief.summary)
        _assert_no_turkish_leaks(res_en.alert.title)
        _assert_no_turkish_leaks(res_en.alert.body)
        _assert_no_turkish_leaks(res_en.alert.probation_badge or "")
        for item in res_en.brief.items:
            _assert_no_turkish_leaks(str(item["title"]))
            _assert_no_turkish_leaks(str(item["reason"]))

        # 2b. fallback_host triggered by URL-only LLM headline in EN -> zero Turkish leaks!
        res_en_fb = await service.finalize_pending_brief(b_en_fb)
        assert res_en_fb is not None
        assert res_en_fb.status == "fallback_host"
        assert res_en_fb.alert.probation_badge == "Verifying 1/2"
        assert "+2 more changes." in res_en_fb.brief.summary
        assert "Bulk list updated" in res_en_fb.brief.headline
        assert "evil.example" not in res_en_fb.brief.model_dump_json().lower()
        assert len(res_en_fb.brief.summary) <= MAX_ANALYST_SUMMARY_CHARS
        _assert_no_turkish_leaks(res_en_fb.brief.headline)
        _assert_no_turkish_leaks(res_en_fb.brief.summary)
        _assert_no_turkish_leaks(res_en_fb.alert.title)
        _assert_no_turkish_leaks(res_en_fb.alert.body)
        _assert_no_turkish_leaks(res_en_fb.alert.probation_badge or "")
        for item in res_en_fb.brief.items:
            _assert_no_turkish_leaks(str(item["title"]))
            _assert_no_turkish_leaks(str(item["reason"]))

        # 2c. Startup sweep in EN (0 LLM calls, ForbiddenLLM) -> localized EN fallback + badge!
        sweep_service = AnalystService(
            db=db,
            llm=ForbiddenLLM(),
            locale_resolver=_resolve_from_db,
            now_fn=lambda: _T1,
        )
        recovered = await sweep_service.sweep_pending_briefs_on_startup()
        assert recovered == 1
        swept_brief = await db.run(lambda c: RadarBriefRepository.get(c, b_en_sweep))
        assert swept_brief is not None
        assert swept_brief.status == "fallback_host"
        assert "+1 more change." in swept_brief.summary
        _assert_no_turkish_leaks(swept_brief.headline)
        _assert_no_turkish_leaks(swept_brief.summary)
        alerts, _ = await db.run(lambda c: AlertRepository.list_page(c, limit=20))
        swept_alert = next(a for a in alerts if a.brief_id == b_en_sweep)
        assert swept_alert.probation_badge == "Verifying 1/2"
        _assert_no_turkish_leaks(swept_alert.title)
        _assert_no_turkish_leaks(swept_alert.body)
    finally:
        await db.close()


async def test_analyst_service_locale_resolver_resilience_and_assertion_propagation(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = Database(tmp_path / "locale_resilience.db")
    await db.initialize()
    try:

        def _seed(conn: sqlite3.Connection, idx: int) -> str:
            sid = f"src_{idx}"
            rid = f"run_{idx}"
            SourceRepository.insert(conn, _make_source(sid, name=f"Source {idx}"))
            SourceSpecRepository.insert(conn, sid, _make_spec(), created_at=_T0)
            RunRepository.insert(conn, _make_run(rid, sid))
            evt = _make_event(
                f"evt_{idx}",
                source_id=sid,
                run_id=rid,
                record_key=f"rec_{idx}",
                kind="new",
                after={"id": f"rec_{idx}", "title": f"Grant {idx}"},
            )
            ChangeEventRepository.insert(conn, evt)
            brief = AnalystService(db=db, llm=None, now_fn=lambda: _T1).create_pending_brief_in_tx(
                conn, radar_id=None, source_id=sid, run_id=rid, events=[evt]
            )
            assert brief is not None
            return brief.brief_id

        # 1. Invalid locale returned by resolver -> falls back to default_locale="en".
        b1 = await db.run(lambda c: _seed(c, 1))
        svc_invalid = AnalystService(
            db=db,
            llm=None,
            default_locale="en",
            locale_resolver=lambda _conn: "de",  # type: ignore[arg-type,return-value]
            now_fn=lambda: _T1,
        )
        res1 = await svc_invalid.finalize_pending_brief(b1)
        assert res1 is not None
        assert res1.brief.headline == "Source 1: 1 new record"
        _assert_no_turkish_leaks(res1.brief.headline)
        _assert_no_turkish_leaks(res1.brief.summary)

        # 2. Resolver raising RuntimeError -> falls back cleanly with redacted warning log.
        b2 = await db.run(lambda c: _seed(c, 2))
        secret_tok = "LOCALE_RESOLVER_SECRET_888"

        def _failing_resolver(_conn: sqlite3.Connection) -> Locale:
            raise RuntimeError(f"prefs table error {secret_tok}")

        svc_err = AnalystService(
            db=db,
            llm=None,
            default_locale="en",
            locale_resolver=_failing_resolver,
            secrets_provider=lambda: (secret_tok,),
            now_fn=lambda: _T1,
        )
        with caplog.at_level(logging.WARNING, logger="faren.agent.analyst"):
            res2 = await svc_err.finalize_pending_brief(b2)
        assert res2 is not None
        assert res2.brief.headline == "Source 2: 1 new record"
        assert secret_tok not in caplog.text

        # 3. Resolver raising AssertionError -> propagates uncaught (C6).
        b3 = await db.run(lambda c: _seed(c, 3))

        def _assert_resolver(_conn: sqlite3.Connection) -> Locale:
            raise AssertionError("locale resolver invariant")

        svc_assert = AnalystService(
            db=db,
            llm=None,
            locale_resolver=_assert_resolver,
            now_fn=lambda: _T1,
        )
        with pytest.raises(AssertionError, match="locale resolver invariant"):
            await svc_assert.finalize_pending_brief(b3)
    finally:
        await db.close()


async def test_analyst_service_dynamic_secrets_provider_redacts_prompts_outputs_urls_and_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = Database(tmp_path / "dynamic_secrets.db")
    await db.initialize()
    try:
        static_secret = "STATIC_CONFIG_SECRET_111"
        dynamic_vault: list[str] = []

        fake = FakeLLM(
            responses={
                "analyst-primary": [
                    _analyst_outcome(
                        {
                            "headline": (
                                f"New notice {static_secret} DYNAMIC_DB_SECRET_222 "
                                "https://evil.example/click"
                            ),
                            "summary": (
                                "Details contain DYNAMIC_DB_SECRET_222 and "
                                f"{static_secret} with www.evil.example/phish."
                            ),
                            "items": [
                                {
                                    "source_id": "src_1",
                                    "record_key": "rec_1",
                                    "priority": "high",
                                    "score": 0.9,
                                    "reason": (
                                        "Important update DYNAMIC_DB_SECRET_222 "
                                        f"and {static_secret}"
                                    ),
                                }
                            ],
                        }
                    )
                ]
            }
        )
        spy = _SpyPublisher()
        # Service is constructed BEFORE DYNAMIC_DB_SECRET_222 is added to dynamic_vault!
        service = AnalystService(
            db=db,
            llm=_make_analyst_router(fake),
            event_publisher=spy,
            secrets=(static_secret,),
            secrets_provider=lambda: tuple(dynamic_vault),
            default_locale="en",
            now_fn=lambda: _T1,
        )

        # Simulate user adding a Tier 1 DB secret at runtime via POST /api/secrets.
        dynamic_secret = "DYNAMIC_DB_SECRET_222"
        dynamic_vault.append(dynamic_secret)

        def _seed(conn: sqlite3.Connection) -> tuple[str, str]:
            SourceRepository.insert(conn, _make_source("src_1", name=f"Portal {dynamic_secret}"))
            SourceSpecRepository.insert(conn, "src_1", _make_spec(), created_at=_T0)
            RunRepository.insert(conn, _make_run("run_1", "src_1"))
            RunRepository.insert(conn, _make_run("run_2", "src_1"))

            rec1 = Record(
                record_key="rec_1",
                data={
                    "id": "rec_1",
                    "title": f"Grant Notice {dynamic_secret} {static_secret}",
                    "detail_url": f"https://example.edu/private?auth={dynamic_secret}",
                },
                status="active",
                first_seen=_T1,
                last_seen=_T1,
            )
            RecordRepository.insert(conn, "src_1", rec1)
            evt1 = _make_event(
                "evt_1",
                source_id="src_1",
                run_id="run_1",
                record_key="rec_1",
                kind="new",
                after=rec1.data,
            )
            evt2 = _make_event(
                "evt_2",
                source_id="src_1",
                run_id="run_2",
                record_key="rec_1",
                kind="changed",
                changed_fields=["title"],
                after=rec1.data,
            )
            ChangeEventRepository.insert_many(conn, [evt1, evt2])
            b1 = service.create_pending_brief_in_tx(
                conn, radar_id=None, source_id="src_1", run_id="run_1", events=[evt1]
            )
            b2 = service.create_pending_brief_in_tx(
                conn, radar_id=None, source_id="src_1", run_id="run_2", events=[evt2]
            )
            assert b1 is not None and b2 is not None
            return b1.brief_id, b2.brief_id

        b1_id, b2_id = await db.run(_seed)

        # 1. LLM path redacts static + dynamic secrets across prompt, brief, alert, and SSE.
        res1 = await service.finalize_pending_brief(b1_id)
        assert res1 is not None
        assert res1.status == "ok"
        sent_user_prompt = fake.invocations[0].messages[-1]["content"]
        assert dynamic_secret not in sent_user_prompt
        assert static_secret not in sent_user_prompt

        sse_evt = spy.events[-1]
        assert isinstance(sse_evt, AnalystCompletedEvent)
        for blob in (
            res1.brief.model_dump_json(),
            res1.alert.model_dump_json(),
            sse_evt.model_dump_json(),
        ):
            assert dynamic_secret not in blob
            assert static_secret not in blob
            assert "evil.example" not in blob.lower()
        # Secret-bearing URL dropped from both item and alert links!
        assert res1.brief.items[0]["url"] is None
        assert res1.alert.links == []
        _assert_no_turkish_leaks(res1.brief.headline)
        _assert_no_turkish_leaks(res1.brief.summary)

        # 2. Error-triggered fallback_host redacts dynamically added secret in logs & brief.
        rotated_secret = "ROTATED_DB_SECRET_333"
        dynamic_vault.append(rotated_secret)
        failing_service = AnalystService(
            db=db,
            llm=_FailingLLM(RuntimeError(f"upstream failed with {rotated_secret}")),
            secrets=(static_secret,),
            secrets_provider=lambda: tuple(dynamic_vault),
            default_locale="en",
            now_fn=lambda: _T1,
        )
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="faren.agent.analyst"):
            res2 = await failing_service.finalize_pending_brief(b2_id)
        assert res2 is not None
        assert res2.status == "fallback_host"
        assert rotated_secret not in caplog.text
        assert dynamic_secret not in res2.brief.model_dump_json()
        assert static_secret not in res2.brief.model_dump_json()
        assert res2.brief.items[0]["url"] is None
        _assert_no_turkish_leaks(res2.brief.headline)
        _assert_no_turkish_leaks(res2.brief.summary)
    finally:
        await db.close()


async def test_analyst_en_fallback_long_summary_truncation_preserves_overflow_tail(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "en_overflow_trunc.db")
    await db.initialize()
    try:
        service = AnalystService(
            db=db,
            llm=None,
            default_locale="en",
            now_fn=lambda: _T1,
        )

        def _seed(conn: sqlite3.Connection) -> str:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_long",
                    name="Long Title Scholarship Monitoring Radar " + ("Alpha " * 12),
                    description="Long summary overflow test",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            events: list[ChangeEvent] = []
            for s_idx in range(1, 7):
                sid = f"src_long_{s_idx}"
                SourceRepository.insert(
                    conn,
                    _make_source(
                        sid,
                        name=f"University Department Grants Portal {s_idx} " + ("Board " * 10),
                        radar_id="rad_long",
                    ),
                )
                SourceSpecRepository.insert(conn, sid, _make_spec(), created_at=_T0)
                RunRepository.insert(conn, _make_run(f"run_long_{s_idx}", sid))
                for r_idx in range(1, 4):
                    rkey = f"rec_{s_idx}_{r_idx}"
                    title = f"Fellowship Announcement {s_idx}-{r_idx} " + ("Details " * 15)
                    data = {"id": rkey, "title": title}
                    RecordRepository.insert(
                        conn,
                        sid,
                        Record(
                            record_key=rkey,
                            data=data,
                            status="active",
                            first_seen=_T1,
                            last_seen=_T1,
                        ),
                    )
                    events.append(
                        _make_event(
                            f"evt_long_{s_idx}_{r_idx}",
                            source_id=sid,
                            run_id=f"run_long_{s_idx}",
                            record_key=rkey,
                            kind="new",
                            after=data,
                        )
                    )
                events.append(
                    _make_event(
                        f"evt_long_bulk_{s_idx}",
                        source_id=sid,
                        run_id=f"run_long_{s_idx}",
                        record_key=None,
                        kind="bulk_summary",
                        after={"new_count": 10, "changed_count": 2, "gone_count": 3},
                    )
                )
            ChangeEventRepository.insert_many(conn, events)
            brief = service.create_pending_brief_in_tx(
                conn,
                radar_id="rad_long",
                source_id=None,
                run_id=None,
                events=events,
            )
            assert brief is not None
            return brief.brief_id

        brief_id = await db.run(_seed)
        res = await service.finalize_pending_brief(brief_id)
        assert res is not None
        assert res.status == "fallback_host"
        assert len(res.brief.items) == MAX_ANALYST_EVENTS_FOR_LLM == 15
        assert len(res.brief.summary) <= MAX_ANALYST_SUMMARY_CHARS
        assert res.brief.summary.endswith("+3 more changes.")
        _assert_no_turkish_leaks(res.brief.headline)
        _assert_no_turkish_leaks(res.brief.summary)
    finally:
        await db.close()
