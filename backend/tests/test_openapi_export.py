"""Tests for deterministic OpenAPI schema export (Task 14 & M1a Task 3)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from faren.api.export_openapi import DEFAULT_OUTPUT_PATH, export_openapi_schema, main


def test_openapi_export_is_deterministic_and_includes_sse_and_health_schemas(
    tmp_path: Path,
) -> None:
    out1 = tmp_path / "openapi1.json"
    out2 = tmp_path / "openapi2.json"
    schema = export_openapi_schema(out1)
    export_openapi_schema(out2)

    assert out1.read_text(encoding="utf-8") == out2.read_text(encoding="utf-8")
    schemas = schema["components"]["schemas"]
    assert "HealthResponse" in schemas
    assert "SSEEvent" in schemas
    assert "HeartbeatPayload" in schemas
    assert "ToolRegistry" not in schemas
    assert "Skill" not in schemas
    parsed = json.loads(out1.read_text(encoding="utf-8"))
    assert "/api/events" in parsed["paths"]
    assert "/api/health" in parsed["paths"]


def test_openapi_schema_exposes_discriminated_sse_union_and_cursor_paginated_dtos(
    tmp_path: Path,
) -> None:
    schema = export_openapi_schema(tmp_path / "openapi.json")
    schemas = schema["components"]["schemas"]

    expected_event_mapping = {
        "system.heartbeat": "#/components/schemas/SystemHeartbeatEvent",
        "run.started": "#/components/schemas/RunStartedEvent",
        "fetch.completed": "#/components/schemas/FetchCompletedEvent",
        "extract.completed": "#/components/schemas/ExtractCompletedEvent",
        "diff.computed": "#/components/schemas/DiffComputedEvent",
        "health.changed": "#/components/schemas/HealthChangedEvent",
        "explore.updated": "#/components/schemas/ExploreUpdatedEvent",
        "graduation.changed": "#/components/schemas/GraduationChangedEvent",
        "repair.started": "#/components/schemas/RepairStartedEvent",
        "repair.completed": "#/components/schemas/RepairCompletedEvent",
        "analyst.completed": "#/components/schemas/AnalystCompletedEvent",
        "spec.updated": "#/components/schemas/SpecUpdatedEvent",
        "action.pending": "#/components/schemas/ActionPendingEvent",
        "run.finished": "#/components/schemas/RunFinishedEvent",
    }
    expected_payload_by_event = {
        "SystemHeartbeatEvent": "#/components/schemas/HeartbeatPayload",
        "RunStartedEvent": "#/components/schemas/RunStartedPayload",
        "FetchCompletedEvent": "#/components/schemas/FetchCompletedPayload",
        "ExtractCompletedEvent": "#/components/schemas/ExtractCompletedPayload",
        "DiffComputedEvent": "#/components/schemas/DiffComputedPayload",
        "HealthChangedEvent": "#/components/schemas/HealthChangedPayload",
        "ExploreUpdatedEvent": "#/components/schemas/ExploreUpdatedPayload",
        "GraduationChangedEvent": "#/components/schemas/GraduationChangedPayload",
        "RepairStartedEvent": "#/components/schemas/RepairStartedPayload",
        "RepairCompletedEvent": "#/components/schemas/RepairCompletedPayload",
        "AnalystCompletedEvent": "#/components/schemas/AnalystCompletedPayload",
        "SpecUpdatedEvent": "#/components/schemas/SpecUpdatedPayload",
        "ActionPendingEvent": "#/components/schemas/ActionPendingPayload",
        "RunFinishedEvent": "#/components/schemas/RunFinishedPayload",
    }

    sse_schema = schemas["SSEEvent"]
    assert "oneOf" in sse_schema
    assert {entry["$ref"] for entry in sse_schema["oneOf"]} == set(expected_event_mapping.values())
    assert sse_schema["discriminator"] == {
        "propertyName": "type",
        "mapping": expected_event_mapping,
    }

    for event_name, payload_ref in expected_payload_by_event.items():
        assert event_name in schemas
        payload_name = payload_ref.rsplit("/", 1)[-1]
        assert payload_name in schemas
        assert schemas[event_name]["properties"]["payload"] == {"$ref": payload_ref}

    for dto_name in (
        "HealthResponse",
        "LatestRunSummaryDTO",
        "CanaryDiffRowDTO",
        "ProbationVerificationDTO",
        "SourceSummaryDTO",
        "SourceDetailDTO",
        "RecordDTO",
        "RecordsListResponse",
        "ChangeEventDTO",
        "ChangeEventsListResponse",
        "RunTriggerRequest",
        "RunTriggerResponse",
        "ExploreCandidateSpecSummaryDTO",
        "ExploreSessionDTO",
        "ExploreStartRequest",
        "ExploreStartResponse",
        "ExploreApproveRequest",
        "ExploreApproveResponse",
        "ExploreRejectRequest",
        "ExploreRejectResponse",
        "ReExploreRequest",
        "ReplayRequest",
        "ReplayVerificationResponse",
        "ProbationStatusResponse",
        "RadarSummaryDTO",
        "RadarDetailDTO",
        "RadarsListResponse",
        "RadarCreateRequest",
        "RadarUpdateRequest",
        "RadarBatchStartResponse",
        "SourceScheduleUpdateRequest",
        "SourceRebaselineRequest",
        "SourceRebaselineResponse",
        "RepairAttemptSummaryDTO",
        "SourceRepairTriggerRequest",
        "SourceRepairStartResponse",
        "BriefItemScoreDTO",
        "BriefDTO",
        "BriefsListResponse",
        "AlertLinkDTO",
        "AlertDTO",
        "AlertsListResponse",
        "AlertsReadAllResponse",
        "FeedbackDTO",
        "FeedbackCreateRequest",
        "FeedbackListResponse",
        "PendingActionDTO",
        "PendingActionsListResponse",
        "ActionApproveRequest",
        "ActionRejectRequest",
        "SkillDTO",
        "SkillsListResponse",
        "SkillCreateRequest",
        "SkillUpdateRequest",
        "SkillDeleteResponse",
        "SkillExportResponse",
        "SkillImportRequest",
        "RecordSchema",
        "FieldDef",
        "Expectations",
    ):
        assert dto_name in schemas, f"Missing DTO schema {dto_name!r}"

    for expected_path in (
        "/api/sources/explore",
        "/api/sources/{source_id}/explore-session",
        "/api/explore-sessions/{session_id}",
        "/api/explore-sessions/{session_id}/approve",
        "/api/explore-sessions/{session_id}/reject",
        "/api/sources/{source_id}/re-explore",
        "/api/sources/{source_id}/replay",
        "/api/sources/{source_id}/probation",
        "/api/sources/{source_id}/schedule",
        "/api/sources/{source_id}/rebaseline",
        "/api/sources/{source_id}/repair",
        "/api/radars",
        "/api/radars/{radar_id}",
        "/api/radars/{radar_id}/run",
        "/api/briefs",
        "/api/alerts",
        "/api/alerts/{alert_id}/read",
        "/api/alerts/read-all",
        "/api/feedback",
        "/api/feedback/{feedback_id}",
        "/api/actions",
        "/api/actions/{action_id}",
        "/api/actions/{action_id}/approve",
        "/api/actions/{action_id}/reject",
        "/api/skills",
        "/api/skills/{skill_id}",
        "/api/skills/{skill_id}/export",
        "/api/skills/import",
    ):
        assert expected_path in schema["paths"], f"Missing OpenAPI path {expected_path!r}"
    assert "delete" in schema["paths"]["/api/sources/{source_id}"]
    assert "patch" in schema["paths"]["/api/sources/{source_id}/schedule"]
    assert "post" in schema["paths"]["/api/sources/{source_id}/rebaseline"]
    assert "post" in schema["paths"]["/api/sources/{source_id}/repair"]
    assert "post" in schema["paths"]["/api/radars"]
    assert "patch" in schema["paths"]["/api/radars/{radar_id}"]
    assert "delete" in schema["paths"]["/api/radars/{radar_id}"]
    assert "post" in schema["paths"]["/api/radars/{radar_id}/run"]
    assert "delete" in schema["paths"]["/api/feedback/{feedback_id}"]

    assert "dev_loopback_allow" in schemas["HealthResponse"]["properties"]
    assert schemas["HealthResponse"]["properties"]["dev_loopback_allow"].get("default") == []
    assert "sandbox_image_pin_source" in schemas["HealthResponse"]["properties"]
    assert schemas["HealthResponse"]["properties"]["sandbox_image_pin_source"].get("default") == (
        "none"
    )
    assert "llm_configured" in schemas["HealthResponse"]["properties"]
    assert schemas["HealthResponse"]["properties"]["llm_configured"].get("default") is False
    assert "next_cursor" in schemas["RecordsListResponse"]["properties"]
    assert "total_count" in schemas["RecordsListResponse"]["properties"]
    assert "is_stale" in schemas["RecordsListResponse"]["properties"]
    assert "next_cursor" in schemas["ChangeEventsListResponse"]["properties"]
    assert "total_count" in schemas["ChangeEventsListResponse"]["properties"]
    assert "last_run_status" in schemas["SourceSummaryDTO"]["properties"]
    assert "extractor_kind" in schemas["SourceSummaryDTO"]["properties"]
    assert "probation_verified_runs" in schemas["SourceSummaryDTO"]["properties"]
    assert "probation_required_runs" in schemas["SourceSummaryDTO"]["properties"]
    assert "latest_explore_state" in schemas["SourceSummaryDTO"]["properties"]
    assert "radar_id" in schemas["SourceSummaryDTO"]["properties"]
    assert "schedule_enabled" in schemas["SourceSummaryDTO"]["properties"]
    assert "schedule_interval_s" in schemas["SourceSummaryDTO"]["properties"]
    assert "notify_on_gone" in schemas["SourceSummaryDTO"]["properties"]
    assert "next_run_at" in schemas["SourceSummaryDTO"]["properties"]
    assert "consecutive_fetch_errors" in schemas["SourceSummaryDTO"]["properties"]
    assert "last_run_status" in schemas["SourceDetailDTO"]["properties"]
    assert "last_error_message" in schemas["SourceDetailDTO"]["properties"]
    assert "is_stale" in schemas["SourceDetailDTO"]["properties"]
    assert "schema_locked" in schemas["SourceDetailDTO"]["properties"]
    assert "latest_run_summary" in schemas["SourceDetailDTO"]["properties"]
    assert "latest_probation_failure" in schemas["SourceDetailDTO"]["properties"]
    assert "repair_attempts_for_incident" in schemas["SourceDetailDTO"]["properties"]
    assert "latest_repair_attempt" in schemas["SourceDetailDTO"]["properties"]
    assert "patch_ops_json" not in schemas["RepairAttemptSummaryDTO"]["properties"]
    assert "bulk_summary" not in schemas["LatestRunSummaryDTO"]["properties"]
    assert schemas["ExploreCandidateSpecSummaryDTO"]["properties"]["summary"]["maxLength"] == 500
    assert schemas["ProbationVerificationDTO"]["properties"]["diff_table"]["type"] == "array"
    assert "ToolRegistry" not in schemas
    assert "Skill" not in schemas


def test_openapi_export_writes_sorted_utf8_json_with_trailing_newline_and_no_db_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_dir = tmp_path / "db_state"
    xdg_dir = tmp_path / "xdg_state"
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    monkeypatch.setenv("FAREN_DB_PATH", str(db_dir / "faren.db"))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_dir))
    monkeypatch.chdir(work_dir)

    out_path = tmp_path / "nested" / "dir" / "openapi.json"
    schema = export_openapi_schema(out_path)

    raw_bytes = out_path.read_bytes()
    text = raw_bytes.decode("utf-8")
    assert text.endswith("\n")
    assert not text.endswith("\n\n")
    assert b"\r\n" not in raw_bytes

    parsed = json.loads(text)
    assert parsed == schema
    expected_canonical = json.dumps(parsed, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert text == expected_canonical

    assert not db_dir.exists()
    assert not xdg_dir.exists()
    assert list(work_dir.iterdir()) == []
    assert list(tmp_path.rglob("*.db*")) == []
    assert list(tmp_path.rglob("*.sqlite*")) == []


def test_openapi_export_cli_supports_explicit_and_default_paths_without_touching_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert DEFAULT_OUTPUT_PATH == Path("frontend/openapi.json")

    db_file = tmp_path / "must_not_exist" / "faren.db"
    work_dir = tmp_path / "repo_root"
    work_dir.mkdir()
    monkeypatch.setenv("FAREN_DB_PATH", str(db_file))
    monkeypatch.chdir(work_dir)

    main([])
    default_out = work_dir / DEFAULT_OUTPUT_PATH
    assert default_out.is_file()

    explicit_out = tmp_path / "explicit" / "openapi.json"
    env = os.environ.copy()
    env["FAREN_DB_PATH"] = str(db_file)
    result = subprocess.run(
        [sys.executable, "-m", "faren.api.export_openapi", str(explicit_out)],
        cwd=work_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"CLI failed: stdout={result.stdout!r}, stderr={result.stderr!r}"
    assert explicit_out.read_bytes() == default_out.read_bytes()
    assert not db_file.exists()
    assert not db_file.parent.exists()
