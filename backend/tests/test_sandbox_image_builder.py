"""L1 tests for locked-inputs sandbox image artifacts, license allowlist, and CLI wiring."""

from __future__ import annotations

import ast
import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from faren.__main__ import main, parse_args
from faren.sandbox.image_builder import (
    DEFAULT_SANDBOX_IMAGE_REPO,
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    FAREN_SANDBOX_IMAGE_ENV,
    SANDBOX_IMAGE_DIR,
    BuiltSandboxImage,
    SandboxImageBuildError,
    build_sandbox_image,
    resolve_default_image_tag,
    validate_license_allowlist,
)


def test_license_allowlist_rejects_unknown_and_copyleft_packages() -> None:
    """Explicit allowlist rejects unlisted packages (even empty metadata) and copyleft licenses."""
    allowlist = {
        "pkg-mit": "MIT",
        "pkg-mit0": "MIT-0",
        "pillow": "MIT-CMU",
        "pkg-hpnd": "HPND",
        "pkg-bsd2": "BSD-2-Clause",
        "lxml": "BSD-3-Clause",
        "pkg-apache": "Apache-2.0",
        "typing-extensions": "PSF-2.0",
        "cryptography": "Apache-2.0 OR BSD-3-Clause",
        "pypdfium2": "Apache-2.0 / BSD-3-Clause",
        "pkg-compound": "(Apache-2.0 OR BSD-3-Clause) AND MIT",
        "pdfminer-six": "MIT",
    }

    # Approved permissive licenses + PEP 503 normalization + empty metadata on allowlisted pkg.
    valid_installed = {
        "pkg-mit": "MIT",
        "pkg-mit0": "MIT-0",
        "Pillow": "MIT-CMU",
        "pkg-hpnd": "HPND",
        "pkg-bsd2": "BSD-2-Clause",
        "lxml": "BSD-3-Clause",
        "pkg-apache": "Apache-2.0",
        "typing_extensions": "PSF-2.0",
        "cryptography": "Apache-2.0 OR BSD-3-Clause",
        "pypdfium2": "Apache-2.0 / BSD-3-Clause",
        "pkg-compound": "(Apache-2.0 OR BSD-3-Clause) AND MIT",
        "pdfminer.six": "",
    }
    assert validate_license_allowlist(valid_installed, allowlist) == []

    # Unlisted package (pymupdf) fails even when reported license metadata is empty.
    unlisted_empty = validate_license_allowlist({"pymupdf": ""}, allowlist)
    assert len(unlisted_empty) == 1
    assert "pymupdf" in unlisted_empty[0].lower()

    # Unlisted package fails even when reported license is permissive MIT.
    unlisted_mit = validate_license_allowlist({"requests": "MIT"}, allowlist)
    assert len(unlisted_mit) == 1
    assert "requests" in unlisted_mit[0].lower()

    # Copyleft or unknown licenses fail whether reported in installed metadata or allowlist.
    for bad_license in (
        "GPL-3.0",
        "GPL-3.0-only",
        "AGPL-3.0",
        "AGPL-3.0-or-later",
        "LGPL-2.1",
        "MPL-2.0",
        "MIT AND GPL-3.0",
        "MIT OR AGPL-3.0",
        "UNKNOWN",
    ):
        # 1. Installed package reports copyleft/unapproved license despite permissive allowlist.
        violations_installed = validate_license_allowlist(
            {"pkg-mit": bad_license},
            {"pkg-mit": "MIT"},
        )
        assert violations_installed, f"Expected violation for installed license {bad_license!r}"

        # 2. Allowlist itself specifies copyleft/unapproved license.
        violations_allowlist = validate_license_allowlist(
            {"pkg-bad": ""},
            {"pkg-bad": bad_license},
        )
        assert violations_allowlist, f"Expected violation for allowlist license {bad_license!r}"


def test_dockerfile_pins_base_digest_uses_require_hashes_and_nonroot_uid() -> None:
    """Dockerfile pins base digest, enforces --require-hashes, license audit, and UID 10001."""
    dockerfile_path = SANDBOX_IMAGE_DIR / "Dockerfile"
    assert dockerfile_path.is_file()
    content = dockerfile_path.read_text(encoding="utf-8")

    assert re.search(
        r"^FROM python:3\.12-slim@sha256:[0-9a-f]{64}$",
        content,
        flags=re.MULTILINE,
    ), "Dockerfile must pin python:3.12-slim by immutable @sha256:<64-hex> digest"
    assert "--require-hashes" in content
    assert "license_audit.py" in content
    assert "chmod 0555 /out" in content
    assert "USER 10001:10001" in content
    assert 'ENTRYPOINT ["python3", "/opt/faren/harness.py"]' in content
    assert "HOME=/tmp" in content
    assert "PYTHONDONTWRITEBYTECODE=1" in content


def test_cli_parses_sandbox_build_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI parser exposes `faren sandbox build [--tag TAG] [--no-cache]` cleanly."""
    parsed = parse_args(["sandbox", "build", "--tag", "faren-sandbox:test", "--no-cache"])
    assert parsed.command == "sandbox"
    assert parsed.sandbox_command == "build"
    assert parsed.tag == "faren-sandbox:test"
    assert parsed.no_cache is True

    defaults = parse_args(["sandbox", "build"])
    assert defaults.command == "sandbox"
    assert defaults.sandbox_command == "build"
    assert defaults.tag is None
    assert defaults.no_cache is False

    # Missing nested sandbox subcommand exits with non-zero usage error.
    with pytest.raises(SystemExit) as exc_info:
        parse_args(["sandbox"])
    assert exc_info.value.code != 0
    capsys.readouterr()


def test_resolve_default_image_tag_uses_git_sha_or_dev_fallback(tmp_path: Path) -> None:
    """resolve_default_image_tag returns faren-sandbox:<sha> in git repo and :dev outside git."""
    repo_root = Path(__file__).resolve().parents[2]
    repo_tag = resolve_default_image_tag(repo_root)
    assert re.fullmatch(rf"{re.escape(DEFAULT_SANDBOX_IMAGE_REPO)}:[0-9a-f]{{7,40}}", repo_tag)

    fallback_tag = resolve_default_image_tag(tmp_path)
    assert fallback_tag == f"{DEFAULT_SANDBOX_IMAGE_REPO}:dev"


def test_build_sandbox_image_and_cli_dispatch_without_real_docker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """build_sandbox_image invokes docker build + inspect via asyncio and returns Image ID."""
    monkeypatch.delenv("FAREN_DOCKER_BIN", raising=False)
    monkeypatch.setenv("FAREN_DB_PATH", str(tmp_path / "faren.db"))
    fake_image_id = "sha256:" + "a" * 64
    recorded_cmds: list[tuple[str, ...]] = []

    class _FakeProc:
        def __init__(self, returncode: int, stdout: bytes, stderr: bytes) -> None:
            self.returncode = returncode
            self._stdout = stdout
            self._stderr = stderr

        async def communicate(self) -> tuple[bytes, bytes]:
            return self._stdout, self._stderr

        def kill(self) -> None:
            return None

    async def _fake_exec(*cmd: str, **kwargs: Any) -> _FakeProc:
        _ = kwargs
        recorded_cmds.append(cmd)
        if len(cmd) >= 2 and cmd[1] == "build":
            return _FakeProc(0, b"Successfully built\n", b"")
        if len(cmd) >= 3 and cmd[1] == "image" and cmd[2] == "inspect":
            return _FakeProc(0, f"{fake_image_id}\n".encode(), b"")
        raise AssertionError(f"Unexpected command: {cmd!r}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    built = build_sandbox_image(tag="faren-sandbox:unit", no_cache=True)
    assert built == BuiltSandboxImage(tag="faren-sandbox:unit", image_id=fake_image_id)
    assert len(recorded_cmds) == 2

    build_cmd = list(recorded_cmds[0])
    assert build_cmd[0] == "docker"
    assert build_cmd[1] == "build"
    assert "-t" in build_cmd
    assert "faren-sandbox:unit" in build_cmd
    assert "faren-sandbox:latest" in build_cmd
    assert "--no-cache" in build_cmd
    assert str(SANDBOX_IMAGE_DIR) == build_cmd[-1]

    inspect_cmd = list(recorded_cmds[1])
    assert inspect_cmd == [
        "docker",
        "image",
        "inspect",
        "--format",
        "{{.Id}}",
        "faren-sandbox:unit",
    ]

    # When tag is already faren-sandbox:latest, do not duplicate -t faren-sandbox:latest.
    recorded_cmds.clear()
    built_latest = build_sandbox_image(tag="faren-sandbox:latest", also_tag_latest=True)
    assert built_latest == BuiltSandboxImage(tag="faren-sandbox:latest", image_id=fake_image_id)
    assert list(recorded_cmds[0]).count("faren-sandbox:latest") == 1

    # CLI main() prints both tag and sha256 Image ID.
    recorded_cmds.clear()
    main(["sandbox", "build", "--tag", "faren-sandbox:cli-test"])
    captured = capsys.readouterr()
    assert "faren-sandbox:cli-test" in captured.out
    assert fake_image_id in captured.out

    # Non-zero docker build raises SandboxImageBuildError; CLI exits non-zero with error message.
    async def _failing_exec(*cmd: str, **kwargs: Any) -> _FakeProc:
        _ = (cmd, kwargs)
        return _FakeProc(1, b"", b"ERROR: license audit failed")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _failing_exec)
    with pytest.raises(SandboxImageBuildError, match="license audit failed"):
        build_sandbox_image(tag="faren-sandbox:fail")

    with pytest.raises(SystemExit) as exc_info:
        main(["sandbox", "build", "--tag", "faren-sandbox:fail"])
    assert exc_info.value.code == 1
    assert "license audit failed" in capsys.readouterr().err

    # Invalid tags are rejected before invoking docker.
    for bad_tag in ("", "   ", "-evil", "faren sandbox:bad"):
        with pytest.raises(SandboxImageBuildError):
            build_sandbox_image(tag=bad_tag)


def test_license_audit_script_fails_loudly_on_incomplete_or_copyleft_allowlist(
    tmp_path: Path,
) -> None:
    """Container-only license_audit.py exits non-zero when allowlist is missing packages or GPL."""
    audit_path = SANDBOX_IMAGE_DIR / "license_audit.py"

    # Minimal allowlist cannot cover all installed packages in the test venv -> must fail.
    incomplete_allowlist = tmp_path / "incomplete.json"
    incomplete_allowlist.write_text(json.dumps({"pip": "MIT"}), encoding="utf-8")
    proc_incomplete = subprocess.run(
        [sys.executable, str(audit_path), str(incomplete_allowlist)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_incomplete.returncode == 1
    assert "Unlisted package" in proc_incomplete.stderr

    # Copyleft entry in allowlist fails even for a package that exists.
    copyleft_allowlist = tmp_path / "copyleft.json"
    copyleft_allowlist.write_text(json.dumps({"pytest": "GPL-3.0"}), encoding="utf-8")
    proc_copyleft = subprocess.run(
        [sys.executable, str(audit_path), str(copyleft_allowlist)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_copyleft.returncode == 1
    assert "non-approved license" in proc_copyleft.stderr


def _run_license_audit_on_synthetic_metadata(
    tmp_path: Path,
    *,
    case_name: str,
    pkg_name: str,
    allowlist_license: str,
    metadata_lines: list[str],
) -> tuple[str, list[str]]:
    """Run license_audit.extract_reported_license + validate_license_allowlist in a subprocess."""
    dist_info = tmp_path / case_name / f"{pkg_name.replace('-', '_')}-1.0.0.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    metadata_body = "\n".join(
        [
            "Metadata-Version: 2.4",
            f"Name: {pkg_name}",
            "Version: 1.0.0",
            *metadata_lines,
            "",
        ]
    )
    (dist_info / "METADATA").write_text(metadata_body, encoding="utf-8")

    probe = (
        "import importlib.metadata as m, json, pathlib, sys; "
        f"sys.path.insert(0, {str(SANDBOX_IMAGE_DIR)!r}); "
        "import license_audit as la; "
        f"dist = m.PathDistribution(pathlib.Path({str(dist_info)!r})); "
        "reported = la.extract_reported_license(dist); "
        f"violations = la.validate_license_allowlist("
        f"{{{pkg_name!r}: reported}}, {{{pkg_name!r}: {allowlist_license!r}}}); "
        "print(json.dumps({'reported': reported, 'violations': violations}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    return str(payload["reported"]), list(payload["violations"])


@pytest.mark.parametrize(
    ("case_name", "pkg_name", "allowlist_license", "metadata_lines"),
    [
        (
            "bsd_classifier_masked_bsd4_license",
            "example-bsd",
            "BSD-3-Clause",
            [
                "Classifier: License :: OSI Approved :: BSD License",
                "License: BSD-4-Clause",
            ],
        ),
        (
            "mit_classifier_masked_gpl3_license",
            "example-mit",
            "MIT",
            [
                "Classifier: License :: OSI Approved :: MIT License",
                "License: GPL-3.0",
            ],
        ),
        (
            "license_expression_masked_gpl3_license",
            "example-conflict",
            "MIT",
            [
                "License-Expression: MIT",
                "License: GPL-3.0",
            ],
        ),
        (
            "version_attached_gplv3",
            "example-gplv3",
            "MIT",
            ["License: GPLv3"],
        ),
        (
            "version_attached_agplv3",
            "example-agplv3",
            "MIT",
            ["License: AGPLv3"],
        ),
        (
            "version_attached_lgplv2",
            "example-lgplv2",
            "MIT",
            ["License: LGPLv2"],
        ),
        (
            "version_attached_mplv2",
            "example-mplv2",
            "MIT",
            ["License: MPLv2"],
        ),
        (
            "freeform_gplv3_or_later",
            "example-gplv3-phrase",
            "MIT",
            ["License: GPLv3 or later"],
        ),
        (
            "freeform_epl_2_0",
            "example-epl",
            "MIT",
            ["License: EPL 2.0"],
        ),
        (
            "freeform_all_rights_reserved",
            "example-proprietary",
            "MIT",
            ["License: All rights reserved"],
        ),
        (
            "freeform_multiline_unapproved",
            "example-multiline",
            "MIT",
            [
                "License: Custom Unaudited License",
                "        Redistribution requires prior written notice.",
            ],
        ),
        (
            "mit_first_line_multiline_copyleft_second_line",
            "example-multiline-gpl",
            "MIT",
            [
                "License: MIT",
                "        Subject to GPLv3 terms for binary redistribution.",
            ],
        ),
        (
            "pypdfium2_notice_not_transferable_to_other_pkg",
            "other-pkg",
            "Apache-2.0 OR BSD-3-Clause",
            ["License: BSD-3-Clause, Apache-2.0, dependency licenses"],
        ),
    ],
)
def test_license_audit_rejects_masked_versioned_copyleft_and_unapproved_freeform_metadata(
    tmp_path: Path,
    case_name: str,
    pkg_name: str,
    allowlist_license: str,
    metadata_lines: list[str],
) -> None:
    """extract_reported_license never masks unapproved License: fields or versioned copyleft."""
    reported, violations = _run_license_audit_on_synthetic_metadata(
        tmp_path,
        case_name=case_name,
        pkg_name=pkg_name,
        allowlist_license=allowlist_license,
        metadata_lines=metadata_lines,
    )
    assert reported != "", f"{case_name}: expected non-empty unapproved metadata, got ''"
    assert violations, f"{case_name}: expected validation violation for reported={reported!r}"


@pytest.mark.parametrize(
    ("case_name", "pkg_name", "allowlist_license", "metadata_lines", "expected_reported"),
    [
        (
            "beautifulsoup4_mit_license_and_classifier",
            "beautifulsoup4",
            "MIT",
            [
                "License: MIT License",
                "Classifier: License :: OSI Approved :: MIT License",
            ],
            "MIT",
        ),
        (
            "pdfplumber_classifier_only",
            "pdfplumber",
            "MIT",
            ["Classifier: License :: OSI Approved :: MIT License"],
            "MIT",
        ),
        (
            "lxml_bsd3_license",
            "lxml",
            "BSD-3-Clause",
            ["License: BSD-3-Clause"],
            "BSD-3-Clause",
        ),
        (
            "cryptography_dual_spdx",
            "cryptography",
            "Apache-2.0 OR BSD-3-Clause",
            ["License-Expression: Apache-2.0 OR BSD-3-Clause"],
            "Apache-2.0 OR BSD-3-Clause",
        ),
        (
            "pypdfium2_audited_notice",
            "pypdfium2",
            "Apache-2.0 OR BSD-3-Clause",
            ["License: BSD-3-Clause, Apache-2.0, dependency licenses"],
            "Apache-2.0 OR BSD-3-Clause",
        ),
    ],
)
def test_license_audit_accepts_audited_permissive_metadata_forms(
    tmp_path: Path,
    case_name: str,
    pkg_name: str,
    allowlist_license: str,
    metadata_lines: list[str],
    expected_reported: str,
) -> None:
    """Audited permissive metadata forms resolve cleanly and pass allowlist validation."""
    reported, violations = _run_license_audit_on_synthetic_metadata(
        tmp_path,
        case_name=case_name,
        pkg_name=pkg_name,
        allowlist_license=allowlist_license,
        metadata_lines=metadata_lines,
    )
    assert reported == expected_reported
    assert violations == []


def test_checked_in_lockfile_allowlist_and_container_script_invariants() -> None:
    """Verify exported env constants, lockfile hashes, allowlist coverage, and stdlib-only audit."""
    assert FAREN_SANDBOX_IMAGE_ENV == "FAREN_SANDBOX_IMAGE"
    assert FAREN_SANDBOX_IMAGE_DIGEST_ENV == "FAREN_SANDBOX_IMAGE_DIGEST"
    assert DEFAULT_SANDBOX_IMAGE_REPO == "faren-sandbox"

    assert not (SANDBOX_IMAGE_DIR / "__init__.py").exists()
    req_in = SANDBOX_IMAGE_DIR / "requirements.in"
    req_lock = SANDBOX_IMAGE_DIR / "requirements.lock"
    allowlist_path = SANDBOX_IMAGE_DIR / "license_allowlist.json"
    audit_path = SANDBOX_IMAGE_DIR / "license_audit.py"

    for path in (req_in, req_lock, allowlist_path, audit_path):
        assert path.is_file(), f"Expected artifact missing: {path}"

    lock_text = req_lock.read_text(encoding="utf-8")
    pinned_packages = re.findall(
        r"^([A-Za-z0-9][A-Za-z0-9._-]*)==[^\s\\]+",
        lock_text,
        flags=re.MULTILINE,
    )
    assert pinned_packages, "requirements.lock must pin concrete package versions"
    assert "--hash=sha256:" in lock_text

    # Every pinned package in requirements.lock must appear in license_allowlist.json and pass.
    allowlist = json.loads(allowlist_path.read_text(encoding="utf-8"))
    assert isinstance(allowlist, dict)
    installed_from_lock = {pkg: "" for pkg in pinned_packages}
    assert validate_license_allowlist(installed_from_lock, allowlist) == []

    # Container-only license_audit.py must be stdlib-only and never import host faren package.
    tree = ast.parse(audit_path.read_text(encoding="utf-8"), filename=str(audit_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top != "faren"
                assert top in sys.stdlib_module_names
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top != "faren"
            assert top in sys.stdlib_module_names
