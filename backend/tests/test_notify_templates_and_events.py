"""Tests for host-templated notification builder, URL stripping, and M3 event/schedule contracts."""

from __future__ import annotations

import ast
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.events import (
    AnalystCompletedEvent,
    RunStartedPayload,
    make_analyst_completed_event,
    parse_sse_event,
)
from faren.notify import (
    MAX_ALERT_LINKS,
    build_fallback_host_brief,
    extract_record_display_title,
    extract_verified_record_url,
    render_web_alert_from_brief,
    strip_url_like_text,
)
from faren.radar import (
    MAX_ANALYST_ITEMS_FOR_LLM,
    AlertLink,
    ChangeEvent,
    ChangeKind,
    ItemScore,
    compute_next_run_at,
)
from faren.records.models import FieldDef, RecordSchema

_NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)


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
        created_at=_NOW,
    )


def test_strip_url_like_text_removes_all_schemes_and_normalizes_whitespace() -> None:
    text = (
        "Yeni ilan: https://evil.example/phish?a=1&b=2\n"
        "ve HTTP://LOCAL.TEST/x\tftp://files.evil.example/a.zip "
        "mailto:phish@evil.example javascript:alert(1) "
        "DATA:text/html;base64,PHNjcmlwdD4= "
        "www.evil.example/login (www.other.example/p) onaylandı.\r\n\x00"
    )
    cleaned = strip_url_like_text(text)
    assert cleaned == "Yeni ilan: ve onaylandı."
    for forbidden in (
        "http://",
        "https://",
        "ftp://",
        "mailto:",
        "javascript:",
        "data:",
        "www.",
        "evil.example",
        "other.example",
        "\n",
        "\r",
        "\x00",
    ):
        assert forbidden not in cleaned.lower()

    # Normal prose with colons or words ending in data/www must NOT be falsely mangled.
    prose = "Burs tutarı: 5000 TL, metadata:v2, data: 42 kişi, mywww.local etiketi."
    assert strip_url_like_text(prose) == prose

    # URL-only input collapses to empty string so callers can trigger host fallback cleanly.
    assert strip_url_like_text("https://evil.example/only-link") == ""
    assert strip_url_like_text("www.evil.example") == ""
    assert strip_url_like_text("   \n\t  ") == ""

    # Control/zero-width/Cf chars & punctuation-prefixed www. cannot smuggle a URL past stripping.
    assert strip_url_like_text("http\x00s://evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("http\u200bs://evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("http\u00ads://evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("w\u00adww.evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("http\u034fs://evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("http\u061cs://evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("http\u180es://evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("http\U000e0020s://evil.example/phish temiz") == "temiz"
    assert strip_url_like_text("Site:www.evil.example/x temiz") == "Site: temiz"

    # Wrapped URLs collapse cleanly with zero orphan wrapper delimiters.
    assert strip_url_like_text("(https://evil.example/only)") == ""
    assert strip_url_like_text('"www.evil.example"') == ""
    assert strip_url_like_text("'javascript:alert(1)'") == ""
    assert strip_url_like_text("<https://evil.example/phish>") == ""
    assert strip_url_like_text("[https://evil.example/phish]") == ""
    assert strip_url_like_text("Burs (www.evil.com) açıldı.") == "Burs açıldı."
    assert strip_url_like_text("Burs (https://evil.example/a) açıldı.") == "Burs açıldı."
    assert strip_url_like_text("javascript:alert(1)") == ""

    # Whitespace-smuggled javascript: payloads strip cleanly while keeping "data: 42" prose intact.
    assert strip_url_like_text("javascript:\talert(1)") == ""
    assert strip_url_like_text("javascript:\nalert(1)") == ""
    assert strip_url_like_text("javascript: alert(1)") == ""
    assert strip_url_like_text("'javascript: alert(1)'") == ""
    assert strip_url_like_text("Burs (javascript: alert(1)) açıldı.") == "Burs açıldı."
    assert strip_url_like_text("data: 42 kişi başvurdu") == "data: 42 kişi başvurdu"


def test_strip_url_like_text_linear_time_on_100k_hostile_inputs() -> None:
    hostile_inputs = [
        "www." * 25_000,
        "http://" * 15_000,
        "javascript:" * 10_000,
        "javascript:" + (" " * 100_000),
        "(javascript: " * 10_000,
        "\u00ad" * 100_000,
        "(" * 50_000 + "www.evil.example/x" + ")" * 50_000,
        "a" * 100_000,
        "a https://evil.example/" + ("x" * 100_000) + " b",
    ]
    start = time.perf_counter()
    for payload in hostile_inputs:
        result = strip_url_like_text(payload)
        assert "evil.example" not in result
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0, f"strip_url_like_text took too long on 100k inputs: {elapsed:.3f}s"


def test_extract_verified_record_url_prefers_schema_url_fields_and_rejects_unsafe() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str"),
            FieldDef(name="bad_url", type="url", required=False),
            FieldDef(name="detail_link", type="url", required=False),
            FieldDef(name="title", type="str"),
        ]
    )

    # Picks first valid schema url field in schema order, trimming outer whitespace.
    data = {
        "id": "1",
        "bad_url": "javascript:alert(1)",
        "detail_link": "  https://kbu.edu.tr/duyuru/42  ",
        "url": "https://fallback.example/should-not-win",
    }
    assert extract_verified_record_url(data, schema) == "https://kbu.edu.tr/duyuru/42"

    # Falls back to common keys ("url", "link", "href") if schema url fields are absent/invalid.
    fallback_data = {
        "id": "2",
        "bad_url": "/relative/path",
        "detail_link": None,
        "link": " http://127.0.0.1:8765/items/2 ",
    }
    assert extract_verified_record_url(fallback_data, schema) == "http://127.0.0.1:8765/items/2"

    # Without schema, inspects ("url", "link", "href") in priority order.
    assert (
        extract_verified_record_url({"href": "https://a.test/1", "url": "https://b.test/2"})
        == "https://b.test/2"
    )
    assert extract_verified_record_url({"href": "https://a.test/1"}) == "https://a.test/1"

    # Rejects unsafe schemes, relative paths, non-strings, and whitespace inside URLs.
    for unsafe in (
        {"url": "javascript:alert(1)"},
        {"url": "data:text/html,hi"},
        {"url": "ftp://example.com/file"},
        {"url": "/local/page"},
        {"url": "https://example.com/bad path"},
        {"url": 12345},
        {"other": "https://example.com/unlisted"},
    ):
        assert extract_verified_record_url(unsafe) is None


def test_extract_record_display_title_priority_sanitization_and_truncation() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str"),
            FieldDef(name="program", type="str"),
            FieldDef(name="amount", type="int"),
        ]
    )

    # Common title-like keys win first and strip newlines / injected URLs.
    assert (
        extract_record_display_title(
            {"id": "1", "title": "  Bahar Bursu\nhttps://evil.example/x  "},
            "1",
            schema,
        )
        == "Bahar Bursu"
    )
    assert extract_record_display_title({"baslik": "Yurt Başvurusu"}, "rec_1") == "Yurt Başvurusu"

    # Falls back to first non-key str field in schema when common keys are absent.
    assert (
        extract_record_display_title(
            {"id": "KBU-2026", "program": "Yüksek Lisans Bursu", "amount": 5000},
            "KBU-2026",
            schema,
        )
        == "Yüksek Lisans Bursu"
    )

    # Falls back to record_key (formatting composite \x1f cleanly) when no str title exists.
    assert extract_record_display_title({"amount": 5000}, "KBU\x1fmerit-2026") == "KBU · merit-2026"

    # Raw-URL record_key with no title returns a calm non-blank label without URL text.
    url_key_title = extract_record_display_title({}, "https://example.com/post/42")
    assert url_key_title
    assert "http" not in url_key_title.lower()

    # Truncates overlong titles to <= 140 chars single-line.
    long_title = extract_record_display_title({"title": "A" * 200}, "rec_long")
    assert len(long_title) <= 140
    assert "\n" not in long_title


def test_build_fallback_host_brief_single_source_and_multi_source_and_gone() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str"),
            FieldDef(name="title", type="str"),
            FieldDef(name="deadline", type="date", label="Son Başvuru"),
            FieldDef(name="detail_url", type="url", required=False),
        ]
    )
    events = [
        _make_event(
            "evt_1",
            source_id="src_1",
            record_key="burs-1",
            kind="new",
            after={
                "id": "burs-1",
                "title": "Bahar Bursu https://evil.example/inject",
                "deadline": "2026-12-30",
                "detail_url": "https://kbu.edu.tr/burs/1",
            },
        ),
        _make_event(
            "evt_2",
            source_id="src_1",
            record_key="burs-2",
            kind="changed",
            changed_fields=["deadline"],
            before={"id": "burs-2", "title": "Yaz Stajı", "deadline": "2026-12-15"},
            after={"id": "burs-2", "title": "Yaz Stajı", "deadline": "2026-12-20"},
        ),
        _make_event(
            "evt_3",
            source_id="src_2",
            record_key="ilan-9",
            kind="gone",
            before={
                "id": "ilan-9",
                "title": "Eski İlan SECRET_API_XYZ",
                "url": "https://yok.gov.tr/ilan/9",
            },
        ),
        # Quarantined events must be ignored by the host brief builder.
        _make_event(
            "evt_q",
            source_id="src_1",
            record_key=None,
            kind="incident",
            quarantined=True,
        ),
    ]
    record_lookup = {
        ("src_1", "burs-1"): {
            "id": "burs-1",
            "title": "Bahar Bursu https://evil.example/inject",
            "detail_url": "https://kbu.edu.tr/burs/1",
        },
        ("src_1", "burs-2"): {
            "id": "burs-2",
            "title": "Yaz Stajı",
            "detail_url": "javascript:alert(1)",
        },
    }

    headline, summary, items = build_fallback_host_brief(
        source_names={"src_1": "KBU Duyurular", "src_2": "YÖK Bursları"},
        events=events,
        record_lookup=record_lookup,
        schemas={"src_1": schema},
        radar_name="Burs Radarı",
        secrets=("SECRET_API_XYZ",),
    )

    assert "Burs Radarı" in headline
    assert "KBU Duyurular" in summary
    assert "YÖK Bursları" in summary
    assert "evil.example" not in headline
    assert "evil.example" not in summary
    assert "SECRET_API_XYZ" not in headline
    assert "SECRET_API_XYZ" not in summary

    assert len(items) == 3
    by_key = {(item.source_id, item.record_key): item for item in items}

    new_item = by_key[("src_1", "burs-1")]
    assert new_item.priority == "medium"
    assert new_item.score == 0.65
    assert new_item.url == "https://kbu.edu.tr/burs/1"
    assert new_item.title == "Bahar Bursu"
    assert "Yeni kayıt" in new_item.reason

    changed_item = by_key[("src_1", "burs-2")]
    assert changed_item.priority == "medium"
    assert changed_item.score == 0.65
    assert changed_item.url is None  # javascript: rejected!
    assert "Son Başvuru" in changed_item.reason

    gone_item = by_key[("src_2", "ilan-9")]
    assert gone_item.priority == "low"
    assert gone_item.score == 0.4
    assert gone_item.url == "https://yok.gov.tr/ilan/9"
    assert "SECRET_API_XYZ" not in gone_item.title
    assert "kaldırıldı" in gone_item.reason.lower()


def test_build_fallback_host_brief_bulk_summary_without_record_key() -> None:
    bulk_event = _make_event(
        "evt_bulk",
        source_id="src_catalog",
        record_key=None,
        kind="bulk_summary",
        after={
            "reason": "bulk_rotation",
            "new_count": 14,
            "changed_count": 2,
            "gone_count": 12,
        },
    )

    headline, summary, items = build_fallback_host_brief(
        source_names={"src_catalog": "Dönem Kataloğu"},
        events=[bulk_event],
        record_lookup={},
    )

    assert items == []
    assert "Toplu liste güncellendi" in headline
    assert "14 yeni" in headline
    assert "2 değişti" in headline
    assert "12 kaldırıldı" in headline
    assert "Dönem Kataloğu" in summary

    # Mixed bulk_summary (src_catalog) + record-level new (src_burs) attributes each source cleanly.
    mixed_events = [
        bulk_event,
        _make_event(
            "evt_new_mix",
            source_id="src_burs",
            record_key="burs-1",
            kind="new",
            after={"title": "Güz Bursu", "url": "https://example.edu.tr/guz"},
        ),
    ]
    mix_headline, mix_summary, mix_items = build_fallback_host_brief(
        source_names={"src_catalog": "Dönem Kataloğu", "src_burs": "Burslar"},
        events=mixed_events,
        record_lookup={
            ("src_burs", "burs-1"): {"title": "Güz Bursu", "url": "https://example.edu.tr/guz"}
        },
        radar_name="Üniversite Radarı",
    )
    assert len(mix_items) == 1
    assert "Toplu liste güncellendi" in mix_headline
    assert "1 yeni kayıt" in mix_headline
    assert "Dönem Kataloğu kaynağında toplu liste güncellendi" in mix_summary
    assert "Burslar kaynağında 1 yeni kayıt" in mix_summary

    # Empty / quarantined-only input never crashes and returns calm non-blank Turkish copy.
    empty_hl, empty_sum, empty_items = build_fallback_host_brief(
        source_names={"src_1": "KBU Duyurular"},
        events=[],
        record_lookup={},
    )
    assert empty_items == []
    assert empty_hl
    assert empty_sum


def test_build_fallback_host_brief_caps_at_15_items_with_overflow_line() -> None:
    events = [
        _make_event(
            f"evt_{i:02d}",
            source_id="src_1",
            record_key=f"rec_{i:02d}",
            kind="new",
            after={"title": f"Duyuru {i:02d}", "url": f"https://example.edu.tr/d/{i:02d}"},
        )
        for i in range(1, 21)
    ]
    record_lookup = {
        ("src_1", f"rec_{i:02d}"): {
            "title": f"Duyuru {i:02d}",
            "url": f"https://example.edu.tr/d/{i:02d}",
        }
        for i in range(1, 21)
    }

    headline, summary, items = build_fallback_host_brief(
        source_names={"src_1": "Üniversite Duyuruları"},
        events=events,
        record_lookup=record_lookup,
    )

    assert len(items) == MAX_ANALYST_ITEMS_FOR_LLM == 15
    assert "+5 değişiklik daha" in summary
    assert len(headline) <= 240


def test_render_web_alert_from_brief_severity_links_dedup_cap_secrets_and_probation() -> None:
    # 16 items: duplicate link, no-URL item, secret-bearing URL, plus 12 unique -> capped at 10.
    items: list[ItemScore] = [
        ItemScore(
            source_id="src_1",
            record_key="rec_high",
            event_id="evt_high",
            title="Kritik Burs TOP_SECRET_123 https://evil.example/phish",
            priority="high",
            score=0.95,
            reason="Önemli değişiklik",
            url="https://example.edu.tr/burs/high",
        ),
        # Exact duplicate of rec_high link must be deduplicated.
        ItemScore(
            source_id="src_1",
            record_key="rec_high",
            event_id="evt_high_dup",
            title="Kritik Burs Kopya",
            priority="low",
            score=0.2,
            reason="Tekrar",
            url="https://example.edu.tr/burs/high",
        ),
        # No URL -> excluded from AlertLink list.
        ItemScore(
            source_id="src_1",
            record_key="rec_no_url",
            title="Bağlantısız Kayıt",
            priority="medium",
            score=0.6,
            reason="Güncellendi",
            url=None,
        ),
        # URL containing a secret must be dropped rather than leaked into the alert!
        ItemScore(
            source_id="src_1",
            record_key="rec_secret_url",
            title="Gizli URL Kaydı",
            priority="medium",
            score=0.6,
            reason="Güncellendi",
            url="https://example.edu.tr/private?token=TOP_SECRET_123",
        ),
        # Percent-encoded secret in URL must also be dropped!
        ItemScore(
            source_id="src_1",
            record_key="rec_pct_secret_url",
            title="Kodlanmış Gizli URL Kaydı",
            priority="medium",
            score=0.6,
            reason="Güncellendi",
            url="https://example.edu.tr/private?token=TOP_SECRET%2F456",
        ),
    ]
    for idx in range(1, 13):
        items.append(
            ItemScore(
                source_id="src_1",
                record_key=f"rec_{idx}",
                title=f"Kayıt {idx}",
                priority="low",
                score=0.4,
                reason="Yeni kayıt",
                url=f"https://example.edu.tr/burs/{idx}",
            )
        )

    alert = render_web_alert_from_brief(
        alert_id="alt_1",
        brief_id="brf_1",
        radar_id="rad_1",
        radar_name="Burs Radarı",
        source_id="src_1",
        source_name="KBU Duyurular",
        run_id="run_1",
        headline="Yeni burs TOP_SECRET_123 https://evil.example/click",
        summary="Detay için www.evil.example/phish ve Bearer sk-or-v1-secretkey1234567890",
        items=items,
        probation_badge="Doğrulama 1/2",
        created_at=_NOW,
        secrets=("TOP_SECRET_123", "TOP_SECRET/456"),
    )

    assert alert.severity == "high"
    assert alert.probation_badge == "Doğrulama 1/2"
    assert alert.created_at == _NOW
    assert len(alert.links) == MAX_ALERT_LINKS == 10
    assert all(isinstance(link, AlertLink) for link in alert.links)

    # Zero secrets and zero injected URLs anywhere in alert title, body, or links.
    serialized = alert.model_dump_json()
    assert "TOP_SECRET_123" not in serialized
    assert "TOP_SECRET%2F456" not in serialized
    assert "sk-or-v1-secretkey1234567890" not in serialized
    assert "evil.example" not in serialized
    assert alert.links[0].url == "https://example.edu.tr/burs/high"
    assert "TOP_SECRET_123" not in alert.links[0].label
    assert "evil.example" not in alert.links[0].label
    assert all("private?token=" not in link.url for link in alert.links)

    # Empty items default to severity="medium", and wrapped URL-only headline falls back cleanly.
    bulk_alert = render_web_alert_from_brief(
        alert_id="alt_bulk",
        brief_id="brf_bulk",
        radar_id=None,
        radar_name=None,
        source_id="src_1",
        source_name="KBU Duyurular",
        run_id="run_2",
        headline="(https://evil.example/only-url)",
        summary='"www.evil.example/only-url"',
        items=[],
        created_at=_NOW,
    )
    assert bulk_alert.severity == "medium"
    assert bulk_alert.links == []
    assert bulk_alert.title == "KBU Duyurular: Değişiklik özeti"
    assert bulk_alert.body == "KBU Duyurular için doğrulanmış değişiklikler kaydedildi."

    # All-low items produce severity="low".
    low_alert = render_web_alert_from_brief(
        alert_id="alt_low",
        brief_id="brf_low",
        radar_id=None,
        radar_name=None,
        source_id="src_1",
        source_name="KBU Duyurular",
        run_id="run_3",
        headline="KBU Duyurular: 1 kaldırılan kayıt",
        summary="Bir kayıt listeden kaldırıldı.",
        items=[
            ItemScore(
                source_id="src_1",
                record_key="rec_gone",
                title="Eski Duyuru",
                priority="low",
                score=0.4,
                reason="Kayıt listeden kaldırıldı",
                url=None,
            )
        ],
        created_at=_NOW,
    )
    assert low_alert.severity == "low"
    assert low_alert.links == []

    # Benign percent-encoded URL without secrets is preserved cleanly.
    benign_alert = render_web_alert_from_brief(
        alert_id="alt_pct_ok",
        brief_id="brf_pct_ok",
        radar_id=None,
        radar_name=None,
        source_id="src_1",
        source_name="KBU Duyurular",
        run_id="run_4",
        headline="KBU Duyurular: 1 yeni kayıt",
        summary="Yeni duyuru eklendi.",
        items=[
            ItemScore(
                source_id="src_1",
                record_key="rec_pct_ok",
                title="Bahar Bursu",
                priority="medium",
                score=0.65,
                reason="Yeni kayıt eklendi",
                url="https://example.edu.tr/burs/2026%20bahar",
            )
        ],
        created_at=_NOW,
        secrets=("TOP_SECRET_123", "TOP_SECRET/456"),
    )
    assert len(benign_alert.links) == 1
    assert benign_alert.links[0].url == "https://example.edu.tr/burs/2026%20bahar"

    # Naive created_at is rejected.
    with pytest.raises(ValueError, match="timezone-aware"):
        render_web_alert_from_brief(
            alert_id="alt_bad_ts",
            brief_id="brf_1",
            radar_id="rad_1",
            radar_name="Radar",
            source_id=None,
            source_name=None,
            run_id=None,
            headline="Başlık",
            summary="Özet",
            items=[],
            created_at=datetime(2026, 12, 11, 12, 0, 0),
        )

    # Missing both radar_id and source_id raises ValidationError.
    with pytest.raises(ValidationError, match="radar_id or source_id"):
        render_web_alert_from_brief(
            alert_id="alt_orphan",
            brief_id="brf_1",
            radar_id=None,
            radar_name=None,
            source_id=None,
            source_name=None,
            run_id=None,
            headline="Başlık",
            summary="Özet",
            items=[],
            created_at=_NOW,
        )


def test_task2_cross_contract_smoke_events_and_backoff() -> None:
    # Verify Task 2 contracts compose cleanly across radar, events, and notify.
    next_run = compute_next_run_at(_NOW, interval_s=900, consecutive_fetch_errors=2)
    assert next_run == _NOW + timedelta(seconds=3600)

    payload = RunStartedPayload(spec_version=1, trigger="scheduled")
    assert payload.trigger == "scheduled"

    evt = make_analyst_completed_event(
        brief_id="brf_smoke",
        alert_id="alt_smoke",
        status="fallback_host",
        headline="KBU Duyurular: 1 yeni kayıt",
        item_count=1,
        radar_id="rad_smoke",
        source_id="src_smoke",
        run_id="run_smoke",
        now=_NOW,
    )
    parsed = parse_sse_event(evt.model_dump_json())
    assert isinstance(parsed, AnalystCompletedEvent)
    assert parsed == evt


def test_faren_urls_leaf_module_and_cold_subprocess_import_orders() -> None:
    import faren.records as records_pkg
    import faren.records.models as records_models
    import faren.urls as urls_module

    # Backwards-compatible re-exports point to the identical leaf function.
    assert records_models.is_valid_http_url is urls_module.is_valid_http_url
    assert records_pkg.is_valid_http_url is urls_module.is_valid_http_url

    # faren.urls must have ZERO internal faren.* imports (pure leaf module).
    urls_path = Path(urls_module.__file__ or "")
    tree = ast.parse(urls_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("faren")
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith("faren")

    # Cold subprocess imports across Task 2 + storage entrypoints must have zero circular errors.
    import_statements = (
        "import faren.urls",
        "import faren.radar",
        "import faren.radar.models",
        "import faren.events",
        "import faren.notify",
        "import faren.records",
        "import faren.storage.repositories",
        "import faren.radar.models; import faren.records; import faren.notify",
        "import faren.storage.repositories; import faren.events; import faren.notify",
    )
    for stmt in import_statements:
        proc = subprocess.run(
            [sys.executable, "-c", stmt],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Cold import failed for {stmt!r}: {proc.stderr}"


def test_userinfo_url_rejected_in_alert_links_and_item_scores_but_allowed_in_record_validation() -> (  # noqa: E501
    None
):
    from faren.records.models import validate_record_batch
    from faren.urls import is_safe_clickable_http_url, is_valid_http_url

    userinfo_urls = (
        "https://user:pass@example.com/item",
        "https://user@example.com/item",
        "http://:pass@example.com/item",
        "http://@example.com/item",
    )
    for url in userinfo_urls:
        # Record-layer validation stays permissive (D5): no false validation_error/drift.
        assert is_valid_http_url(url) is True
        # Link layer rejects any userinfo.
        assert is_safe_clickable_http_url(url) is False
        assert extract_verified_record_url({"url": url}) is None
        with pytest.raises(ValidationError):
            AlertLink(label="Kayıt", url=url, source_id="src", record_key="k")
        with pytest.raises(ValidationError):
            ItemScore(
                source_id="src",
                record_key="k",
                title="Başlık",
                priority="low",
                score=0.5,
                reason="Neden",
                url=url,
            )

    schema = RecordSchema(
        fields=[FieldDef(name="id", type="str"), FieldDef(name="link", type="url")]
    )
    validated, fill_rate, errors = validate_record_batch(
        [{"id": "1", "link": "https://user:pass@example.com/item"}], schema, ["id"]
    )
    assert errors == []
    assert fill_rate == 1.0
    assert len(validated) == 1
    # Schema url field with userinfo is skipped; a safe fallback key still wins.
    assert (
        extract_verified_record_url(
            {"id": "1", "link": "https://user@example.com/item", "url": "https://example.com/ok"},
            schema,
        )
        == "https://example.com/ok"
    )

    for safe in ("https://example.com/item", "http://127.0.0.1:8765/items/2?q=a@b"):
        assert is_safe_clickable_http_url(safe) is True
        AlertLink(label="Kayıt", url=safe, source_id="src", record_key="k")
    for unsafe in ("javascript:alert(1)", "/relative", "", "https://exa mple.com"):
        assert is_safe_clickable_http_url(unsafe) is False
