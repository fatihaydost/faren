"""Tests for deterministic OpenAPI schema export (Task 14)."""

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
