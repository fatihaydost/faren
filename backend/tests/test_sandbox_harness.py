"""Subprocess contract tests for the container-only sandbox harness and sandbox_unavailable."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from faren.sandbox.base import SandboxRunResult

_IMAGE_DIR = Path(__file__).resolve().parents[1] / "faren" / "sandbox" / "image"
_HARNESS_PATH = _IMAGE_DIR / "harness.py"

_SAMPLE_HTML = "<h1>Scholarships</h1><p>Merhaba Dünya</p>"
_SAMPLE_HTML_BYTES = _SAMPLE_HTML.encode("utf-8")
_SAMPLE_XHR_BYTES = json.dumps({"items": [{"id": "xhr-1", "title": "Grant"}]}).encode("utf-8")


def _stage_run(
    tmp_path: Path,
    extractor_source: str,
    *,
    max_records: int = 10_000,
    extra_files: dict[str, bytes] | None = None,
    readonly_out_dir: bool = False,
) -> tuple[Path, Path]:
    """Create a staged <in_dir> and <out_dir> mimicking DockerSandboxRunner mounts."""
    in_dir = tmp_path / "in"
    files_dir = in_dir / "files"
    out_dir = tmp_path / "out"
    files_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    (files_dir / "doc_000.bin").write_bytes(_SAMPLE_HTML_BYTES)
    xhr_path = files_dir / "xhr" / "0.json"
    xhr_path.parent.mkdir(parents=True, exist_ok=True)
    xhr_path.write_bytes(_SAMPLE_XHR_BYTES)

    if extra_files:
        for rel_path, payload in extra_files.items():
            dest = files_dir / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "bundle_id": "bnd_harness_001",
        "source_id": "src_harness_001",
        "fetched_at": "2026-12-09T22:00:00.000000Z",
        "documents": [
            {
                "url": "https://example.org/announcements",
                "content_type": "text/html; charset=utf-8",
                "status_code": 200,
                "sha256": hashlib.sha256(_SAMPLE_HTML_BYTES).hexdigest(),
                "raw_bytes_path": "doc_000.bin",
                "captured_xhr": [
                    {
                        "url": "https://example.org/api/items.json",
                        "method": "GET",
                        "status_code": 200,
                        "content_type": "application/json",
                        "body_sha256": hashlib.sha256(_SAMPLE_XHR_BYTES).hexdigest(),
                        "raw_bytes_path": "xhr/0.json",
                    }
                ],
            }
        ],
        "max_records": max_records,
    }
    (in_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (in_dir / "extractor.py").write_text(extractor_source, encoding="utf-8")

    if readonly_out_dir:
        (out_dir / "output.json").write_bytes(b"")
        (out_dir / "logs.jsonl").write_bytes(b"")
        os.chmod(out_dir / "output.json", 0o666)
        os.chmod(out_dir / "logs.jsonl", 0o666)
        os.chmod(out_dir, 0o555)

    return in_dir, out_dir


def _run_harness(in_dir: Path, out_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(_HARNESS_PATH),
            "--in-dir",
            str(in_dir),
            "--out-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_harness_happy_path_reads_bundle_files_xhr_and_writes_output_and_logs(
    tmp_path: Path,
) -> None:
    extractor_source = """import json
from datetime import UTC, datetime


def extract(reader, log):
    bundle = reader.bundle
    assert bundle.bundle_id == "bnd_harness_001"
    assert bundle.source_id == "src_harness_001"
    assert isinstance(bundle.fetched_at, datetime)
    assert bundle.fetched_at == datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC)

    doc = bundle.documents[0]
    html_text = reader.read_text(doc)
    html_bytes = reader.read_bytes(doc)
    assert html_bytes == html_text.encode("utf-8")
    assert reader.read_bytes("doc_000.bin") == html_bytes

    xhr = doc.captured_xhr[0]
    xhr_payload = json.loads(reader.read_text(xhr))
    log("info", f"bundle={bundle.bundle_id} url={doc.url}")
    log("debug", f"bytes={len(html_bytes)} xhr_method={xhr.method}")

    return [
        {
            "id": xhr_payload["items"][0]["id"],
            "title": xhr_payload["items"][0]["title"],
            "html_len": len(html_text),
            "url": doc.url,
            "fetched_at": bundle.fetched_at.isoformat(),
        }
    ]
"""
    in_dir, out_dir = _stage_run(tmp_path, extractor_source, readonly_out_dir=True)
    try:
        proc = _run_harness(in_dir, out_dir)
        assert proc.returncode == 0, f"stderr={proc.stderr!r}"
        assert proc.stderr == ""

        output_records = json.loads((out_dir / "output.json").read_text(encoding="utf-8"))
        assert output_records == [
            {
                "id": "xhr-1",
                "title": "Grant",
                "html_len": len(_SAMPLE_HTML),
                "url": "https://example.org/announcements",
                "fetched_at": "2026-12-09T22:00:00+00:00",
            }
        ]

        log_lines = [
            json.loads(line)
            for line in (out_dir / "logs.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert log_lines == [
            {
                "level": "info",
                "message": "bundle=bnd_harness_001 url=https://example.org/announcements",
            },
            {
                "level": "debug",
                "message": f"bytes={len(_SAMPLE_HTML_BYTES)} xhr_method=GET",
            },
        ]
    finally:
        os.chmod(out_dir, 0o755)


def test_harness_blocks_path_traversal_and_symlinks(tmp_path: Path) -> None:
    # 1. Relative traversal "../escape.txt" must fail with exit 1 and ValueError on stderr.
    traversal_src = """def extract(reader, log):
    return [{"leak": reader.read_text("../escape.txt")}]
"""
    in_dir, out_dir = _stage_run(tmp_path / "case_traversal", traversal_src)
    (in_dir / "escape.txt").write_text("SECRET", encoding="utf-8")
    proc = _run_harness(in_dir, out_dir)
    assert proc.returncode == 1
    assert "ValueError" in proc.stderr

    # 2. Absolute path "/etc/passwd" must fail with exit 1 and ValueError on stderr.
    abs_src = """def extract(reader, log):
    return [{"leak": reader.read_text("/etc/passwd")}]
"""
    in_dir_abs, out_dir_abs = _stage_run(tmp_path / "case_abs", abs_src)
    proc_abs = _run_harness(in_dir_abs, out_dir_abs)
    assert proc_abs.returncode == 1
    assert "ValueError" in proc_abs.stderr

    # 3. Symlink inside <in_dir>/files/ pointing outside must be rejected with ValueError.
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("TOP_SECRET", encoding="utf-8")
    symlink_src = """def extract(reader, log):
    return [{"leak": reader.read_text("symlink.txt")}]
"""
    in_dir_sym, out_dir_sym = _stage_run(tmp_path / "case_symlink", symlink_src)
    os.symlink(outside_secret, in_dir_sym / "files" / "symlink.txt")
    proc_sym = _run_harness(in_dir_sym, out_dir_sym)
    assert proc_sym.returncode == 1
    assert "ValueError" in proc_sym.stderr


def test_harness_enforces_immutable_reader_and_bundle(tmp_path: Path) -> None:
    # Attempting to mutate reader.bundle.bundle_id fails with exit 1 (AttributeError).
    mutate_bundle_src = """def extract(reader, log):
    reader.bundle.bundle_id = "mutated"
    return []
"""
    in_dir, out_dir = _stage_run(tmp_path / "mutate_bundle", mutate_bundle_src)
    proc = _run_harness(in_dir, out_dir)
    assert proc.returncode == 1
    assert "AttributeError" in proc.stderr or "FrozenInstanceError" in proc.stderr

    # Attempting to mutate reader attributes, doc attributes, or documents sequence all fail.
    verify_immutability_src = """def extract(reader, log):
    for attempt in (
        lambda: setattr(reader, "bundle", None),
        lambda: setattr(reader.bundle, "source_id", "mutated"),
        lambda: setattr(reader.bundle.documents[0], "url", "https://evil.example"),
        lambda: reader.bundle.documents.append(None),
        lambda: reader.bundle.documents[0].captured_xhr.append(None),
    ):
        try:
            attempt()
        except AttributeError:
            pass
        else:
            raise AssertionError("Expected AttributeError on immutable SnapshotReader/bundle")
    return [{"immutable": True}]
"""
    in_dir_ok, out_dir_ok = _stage_run(tmp_path / "verify_immutable", verify_immutability_src)
    proc_ok = _run_harness(in_dir_ok, out_dir_ok)
    assert proc_ok.returncode == 0, f"stderr={proc_ok.stderr!r}"
    assert json.loads((out_dir_ok / "output.json").read_text(encoding="utf-8")) == [
        {"immutable": True}
    ]


def test_harness_runtime_error_preserves_prior_logs_and_exits_1(tmp_path: Path) -> None:
    failing_src = """def extract(reader, log):
    log("info", "started parsing")
    log("warn", "container missing, about to raise")
    raise RuntimeError("boom: missing #announcements-list")
"""
    in_dir, out_dir = _stage_run(tmp_path, failing_src)
    proc = _run_harness(in_dir, out_dir)

    assert proc.returncode == 1
    assert "RuntimeError" in proc.stderr
    assert "boom: missing #announcements-list" in proc.stderr

    log_lines = [
        json.loads(line)
        for line in (out_dir / "logs.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert log_lines == [
        {"level": "info", "message": "started parsing"},
        {"level": "warn", "message": "container missing, about to raise"},
    ]

    # Extractor attempting sys.exit(0) or sys.exit(66) cannot spoof harness exit codes.
    spoof_src = """import sys
def extract(reader, log):
    sys.exit(0)
"""
    in_dir_spoof, out_dir_spoof = _stage_run(tmp_path / "spoof_exit", spoof_src)
    proc_spoof = _run_harness(in_dir_spoof, out_dir_spoof)
    assert proc_spoof.returncode == 1
    assert "sys.exit" in proc_spoof.stderr


@pytest.mark.parametrize(
    ("case_name", "extractor_source", "max_records"),
    [
        ("dict_return", 'def extract(reader, log):\n    return {"id": "not-a-list"}\n', 10_000),
        (
            "non_dict_item",
            'def extract(reader, log):\n    return [{"id": "ok"}, "not-a-dict"]\n',
            10_000,
        ),
        (
            "non_str_key",
            'def extract(reader, log):\n    return [{1: "non-string-key"}]\n',
            10_000,
        ),
        (
            "opaque_object",
            'def extract(reader, log):\n    return [{"id": "bad", "opaque": object()}]\n',
            10_000,
        ),
        (
            "nan_value",
            'import math\ndef extract(reader, log):\n    return [{"id": "nan", "v": math.nan}]\n',
            10_000,
        ),
        (
            "cyclic_dict",
            (
                "def extract(reader, log):\n"
                '    item = {"id": "cycle"}\n'
                '    item["self"] = item\n'
                "    return [item]\n"
            ),
            10_000,
        ),
        (
            "giant_int",
            'def extract(reader, log):\n    return [{"id": "huge", "n": 10**5000}]\n',
            10_000,
        ),
        (
            "too_many_records",
            'def extract(reader, log):\n    return [{"id": f"r-{i}"} for i in range(5)]\n',
            3,
        ),
    ],
)
def test_harness_bad_return_shapes_exit_65_with_descriptive_stderr(
    tmp_path: Path,
    case_name: str,
    extractor_source: str,
    max_records: int,
) -> None:
    in_dir, out_dir = _stage_run(tmp_path / case_name, extractor_source, max_records=max_records)
    proc = _run_harness(in_dir, out_dir)

    assert proc.returncode == 65, f"{case_name}: rc={proc.returncode}, stderr={proc.stderr!r}"
    assert proc.stderr.strip() != ""


def test_harness_exits_66_on_efbig_oversized_output(tmp_path: Path) -> None:
    oversized_src = """def extract(reader, log):
    return [{"id": "big", "payload": "x" * 1024}]
"""
    in_dir, out_dir = _stage_run(tmp_path, oversized_src)

    # Set kernel RLIMIT_FSIZE=128 before exec'ing harness.py (mirrors Docker --ulimit fsize).
    launcher = (
        "import os, resource, sys; "
        "resource.setrlimit(resource.RLIMIT_FSIZE, (128, 128)); "
        "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])"
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            launcher,
            str(_HARNESS_PATH),
            "--in-dir",
            str(in_dir),
            "--out-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 66, f"rc={proc.returncode}, stderr={proc.stderr!r}"
    assert proc.stderr.strip() != ""


def test_sandbox_run_result_accepts_sandbox_unavailable_status() -> None:
    result = SandboxRunResult(status="sandbox_unavailable", exit_code=-1, duration_s=0.0)
    assert result.status == "sandbox_unavailable"
    assert result.exit_code == -1
    assert result.duration_s == 0.0
    assert result.records == []
    assert result.logs == []
    assert result.oom_killed is False
    assert SandboxRunResult.model_validate_json(result.model_dump_json()) == result


def test_sandbox_image_directory_has_no_init_and_harness_is_stdlib_only() -> None:
    assert not (_IMAGE_DIR / "__init__.py").exists()
    assert _HARNESS_PATH.is_file()

    tree = ast.parse(_HARNESS_PATH.read_text(encoding="utf-8"), filename=str(_HARNESS_PATH))
    forbidden_calls = {"exec", "eval", "compile"}
    allowed_non_stdlib = {"extractor"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
                pytest.fail(f"Forbidden call {node.func.id}() in harness.py")
            if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_calls:
                pytest.fail(f"Forbidden call .{node.func.attr}() in harness.py")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top != "importlib", "harness.py must not use importlib"
                assert top != "faren", "harness.py must never import host faren package"
                assert top in sys.stdlib_module_names or top in allowed_non_stdlib, (
                    f"Non-stdlib import {alias.name!r} in harness.py"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top != "importlib", "harness.py must not use importlib"
            assert top != "faren", "harness.py must never import host faren package"
            assert top in sys.stdlib_module_names or top in allowed_non_stdlib, (
                f"Non-stdlib import {node.module!r} in harness.py"
            )
