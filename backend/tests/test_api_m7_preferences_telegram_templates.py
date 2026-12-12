"""T3 API tests: M7 REST routes (/api/preference-rules, /api/telegram, /api/templates)."""

from __future__ import annotations

import ast
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from faren.api.app import create_app
from faren.fetch.ssrf import FetchPolicy
from faren.records.models import Record
from faren.storage.repositories import (
    FeedbackRepository,
    FeedbackRow,
    RadarRepository,
    RadarRow,
    RecordRepository,
    SourceRepository,
    SourceRow,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_ORIGIN = {"Origin": "http://127.0.0.1:8000", "Host": "127.0.0.1:8000"}
_TS = datetime(2026, 12, 12, 10, 0, 0, tzinfo=UTC)
_FAKE_TG_TOKEN = "112233445:AAFakeApiTelegramToken_0123456789abcde"


def test_zero_production_asserts_across_backend_ast() -> None:
    """AST gate: zero bare assert statements anywhere under backend/faren/ (W1)."""
    root = Path(__file__).resolve().parents[1] / "faren"
    offenders: list[str] = []
    for py_path in sorted(root.rglob("*.py")):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                offenders.append(f"{py_path.relative_to(root)}:{node.lineno}")
    assert offenders == [], f"Production assert(s) found: {offenders}"


@pytest.mark.asyncio
async def test_m7_preference_rules_and_templates_api_end_to_end(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "m7_api.db",
        llm=ForbiddenLLM(),
    )
    async with app.router.lifespan_context(app):
        # Seed radar, source, records, and repeated feedback directly in DB
        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_1",
                    name="Grants Radar",
                    description="Scholarships",
                    status="active",
                    created_at=_TS,
                    updated_at=_TS,
                ),
            )
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_1",
                    name="Portal",
                    seed_url="https://example.org/grants",
                    radar_id="rad_1",
                    graduation_state="scripted",
                    health_state="healthy",
                    created_at=_TS,
                    updated_at=_TS,
                ),
            )
            for idx, title in enumerate(
                ("Sponsored Webinar Alpha", "Sponsored Webinar Beta"), start=1
            ):
                RecordRepository.insert(
                    conn,
                    "src_1",
                    Record(
                        record_key=f"rec_{idx}",
                        data={"title": title},
                        status="active",
                        first_seen=_TS,
                        last_seen=_TS,
                    ),
                )
                FeedbackRepository.upsert(
                    conn,
                    FeedbackRow(
                        feedback_id=f"fb_{idx}",
                        source_id="src_1",
                        record_key=f"rec_{idx}",
                        vote="down",
                        note="ignore webinar",
                        created_at=_TS,
                        updated_at=_TS,
                    ),
                )

        await app.state.db.run(_seed)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            # Origin guard blocks POST without Origin
            no_origin = await client.post(
                "/api/preference-rules",
                headers={"Host": "127.0.0.1:8000"},
                json={"kind": "mute", "pattern": "spam"},
            )
            assert no_origin.status_code == 403

            # Create boost rule
            created = await client.post(
                "/api/preference-rules",
                headers=_ORIGIN,
                json={
                    "kind": "boost",
                    "pattern": "Horizon",
                    "field_name": "title",
                    "weight": 0.4,
                    "scope_radar_id": "rad_1",
                },
            )
            assert created.status_code == 201
            rule_data = created.json()
            rule_id = rule_data["rule_id"]
            assert rule_data["origin"] == "user"
            assert rule_data["weight"] == 0.4

            # Explicit null on non-nullable field returns 422 (W3 parity)
            bad_null = await client.put(
                f"/api/preference-rules/{rule_id}",
                headers=_ORIGIN,
                json={"pattern": None},
            )
            assert bad_null.status_code == 422

            # Nullable reset + kind switch to mute auto-normalizes weight to 0.0 (m2)
            updated = await client.put(
                f"/api/preference-rules/{rule_id}",
                headers=_ORIGIN,
                json={"kind": "mute", "scope_radar_id": None, "field_name": None},
            )
            assert updated.status_code == 200
            assert updated.json()["kind"] == "mute"
            assert updated.json()["weight"] == 0.0
            assert updated.json()["scope_radar_id"] is None
            assert updated.json()["field_name"] is None

            # Deterministic $0 distill works under ForbiddenLLM
            distilled = await client.post(
                "/api/preference-rules/distill",
                headers=_ORIGIN,
                json={"scope_radar_id": "rad_1", "min_occurrences": 2},
            )
            assert distilled.status_code == 200
            dist_json = distilled.json()
            assert dist_json["mode"] == "deterministic"
            assert dist_json["analyzed_feedback_count"] == 2
            assert len(dist_json["created"]) >= 1
            assert all(r["origin"] == "distilled" for r in dist_json["created"])

            # List & delete
            listed = await client.get("/api/preference-rules", headers={"Host": "127.0.0.1:8000"})
            assert listed.status_code == 200
            assert len(listed.json()["items"]) >= 2

            deleted = await client.request(
                "DELETE",
                f"/api/preference-rules/{rule_id}",
                headers={**_ORIGIN, "Content-Type": "application/json"},
                content="{}",
            )
            assert deleted.status_code == 200
            assert deleted.json()["deleted"] is True

            # Unconfigured Telegram status & 409 guards (m3)
            tg_status = await client.get("/api/telegram/status", headers={"Host": "127.0.0.1:8000"})
            assert tg_status.status_code == 200
            assert tg_status.json() == {
                "configured": False,
                "enabled": False,
                "masked_chat_id": None,
                "last_sent_at": None,
                "last_error": None,
            }
            assert (
                await client.put("/api/telegram/settings", headers=_ORIGIN, json={"enabled": True})
            ).status_code == 409
            assert (
                await client.post("/api/telegram/test", headers=_ORIGIN, json={})
            ).status_code == 409
            assert (
                await client.post("/api/telegram/poll-callbacks", headers=_ORIGIN, json={})
            ).status_code == 409

            # Templates gallery GET + one-click built-in skill install (201 then 409)
            tmpls = await client.get("/api/templates", headers={"Host": "127.0.0.1:8000"})
            assert tmpls.status_code == 200
            items = tmpls.json()["items"]
            assert len(items) == 4
            assert {t["recommended_fetch_tier"] for t in items} == {"static_http", "browser"}
            assert all(t["starter_skill_installed"] is False for t in items)

            install1 = await client.post(
                "/api/templates/scholarships_grants/install-skill",
                headers=_ORIGIN,
                json={"scope_radar_id": "rad_1"},
            )
            assert install1.status_code == 201
            assert install1.json()["is_builtin"] is True
            assert install1.json()["slug"] == "scholarships-grants-triage"

            install2 = await client.post(
                "/api/templates/scholarships_grants/install-skill",
                headers=_ORIGIN,
                json={},
            )
            assert install2.status_code == 409

            unknown_tmpl = await client.post(
                "/api/templates/nonexistent/install-skill",
                headers=_ORIGIN,
                json={},
            )
            assert unknown_tmpl.status_code == 404


@pytest.mark.asyncio
async def test_m7_telegram_api_configured_independent_of_llm_c2(tmp_path: Path) -> None:
    """Telegram loads secrets_env_path even when llm=ForbiddenLLM() & routes work via mock."""
    env_file = tmp_path / "telegram.env"
    env_file.write_text(
        f"TELEGRAM_BOT_TOKEN={_FAKE_TG_TOKEN}\n"
        "TELEGRAM_CHAT_ID=777123456\n"
        "TELEGRAM_API_BASE_URL=http://127.0.0.1:19098\n",
        encoding="utf-8",
    )
    sent_payloads: list[dict[str, Any]] = []

    def _tg_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path.endswith("/sendMessage"):
            sent_payloads.append(body)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        return httpx.Response(404, json={"ok": False, "description": "not found"})

    app = create_app(
        db_path=tmp_path / "m7_tg_api.db",
        llm=ForbiddenLLM(),
        secrets_env_path=env_file,
        fetch_policy=FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 19098)})),
        telegram_transport=httpx.MockTransport(_tg_handler),
    )
    async with app.router.lifespan_context(app):
        # Bot token immediately registered in SecretRedactionRegistry (C2)
        snap = app.state.redaction_registry.snapshot()
        assert _FAKE_TG_TOKEN in snap

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            status_resp = await client.get(
                "/api/telegram/status", headers={"Host": "127.0.0.1:8000"}
            )
            assert status_resp.status_code == 200
            st = status_resp.json()
            assert st["configured"] is True
            assert st["enabled"] is False
            assert st["masked_chat_id"] == "*****3456"
            assert _FAKE_TG_TOKEN not in json.dumps(st)

            # Test message succeeds even while auto-push enabled=False (m3)
            test_resp = await client.post("/api/telegram/test", headers=_ORIGIN, json={})
            assert test_resp.status_code == 200
            assert test_resp.json()["ok"] is True
            assert test_resp.json()["message_id"] == 77
            assert len(sent_payloads) == 1
            assert sent_payloads[0]["link_preview_options"] == {"is_disabled": True}

            # Enable auto-push & poll callbacks cleanly
            en_resp = await client.put(
                "/api/telegram/settings", headers=_ORIGIN, json={"enabled": True}
            )
            assert en_resp.status_code == 200
            assert en_resp.json()["enabled"] is True

            poll_resp = await client.post("/api/telegram/poll-callbacks", headers=_ORIGIN, json={})
            assert poll_resp.status_code == 200
            assert poll_resp.json() == {
                "processed": 0,
                "ignored": 0,
                "updated_feedback_ids": [],
            }
