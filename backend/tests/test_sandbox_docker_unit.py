"""L1 unit tests for DockerSandboxConfig, ADR-001 build_docker_argv, and run_dir staging."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.sandbox.base import SnapshotReader
from faren.sandbox.docker_config import (
    CONTAINER_NAME_PREFIX,
    CONTAINER_UID_GID,
    DEFAULT_DOCKER_CPUS,
    DEFAULT_DOCKER_FSIZE_BYTES,
    DEFAULT_DOCKER_MEMORY,
    DEFAULT_DOCKER_PIDS_LIMIT,
    DEFAULT_STDIO_CAPTURE_BYTES,
    FAREN_DOCKER_BIN_ENV,
    SANDBOX_INSTANCE_LABEL_KEY,
    SANDBOX_LABEL_KEY,
    DockerSandboxConfig,
    build_container_name,
    build_docker_argv,
    compute_instance_label,
    validate_image_id,
)
from faren.sandbox.image_builder import (
    DEFAULT_SANDBOX_IMAGE_REPO,
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    FAREN_SANDBOX_IMAGE_ENV,
)
from faren.sandbox.run_dir import (
    IN_DIR_MODE,
    IN_FILE_MODE,
    MANIFEST_SCHEMA_VERSION,
    OUT_FILE_MODE,
    RUN_DIR_MODE,
    StagedRunDir,
    cleanup_run_dir,
    prepare_run_dir,
)
from faren.sources.models import CapturedXHR, SnapshotBundle, SnapshotDoc

_VALID_IMAGE_ID = "sha256:" + "a" * 64
_OTHER_IMAGE_ID = "sha256:" + "b" * 64


def test_build_docker_argv_matches_adr001_flags_verbatim(tmp_path: Path) -> None:
    """build_docker_argv emits the exact ordered ADR-001 Amendment 1 flag set with no --rm."""
    run_base_dir = tmp_path / "sandbox-runs"
    run_dir = run_base_dir / "faren-sb-run_001"
    container_name = build_container_name("run_001")
    assert container_name == "faren-sb-run_001"

    config = DockerSandboxConfig(run_base_dir=run_base_dir)
    expected_instance_id = compute_instance_label(run_base_dir)
    assert config.instance_id == expected_instance_id
    assert config.image_ref == f"{DEFAULT_SANDBOX_IMAGE_REPO}:latest"
    assert config.expected_image_id is None
    assert config.memory == DEFAULT_DOCKER_MEMORY == "512m"
    assert config.cpus == DEFAULT_DOCKER_CPUS == "1"
    assert config.pids_limit == DEFAULT_DOCKER_PIDS_LIMIT == 64
    assert config.fsize_bytes == DEFAULT_DOCKER_FSIZE_BYTES == 10_485_760
    assert config.tmpfs_size == "64m"
    assert config.max_stdio_bytes == DEFAULT_STDIO_CAPTURE_BYTES == 65_536
    assert config.docker_bin == "docker"

    argv = build_docker_argv(
        container_name=container_name,
        verified_image_id=_VALID_IMAGE_ID,
        run_dir=run_dir,
        config=config,
    )

    assert argv == [
        "docker",
        "run",
        "--pull=never",
        "--name",
        "faren-sb-run_001",
        "--label",
        f"{SANDBOX_LABEL_KEY}=1",
        "--label",
        f"{SANDBOX_INSTANCE_LABEL_KEY}={expected_instance_id}",
        "--log-driver=none",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "--user",
        CONTAINER_UID_GID,
        "--memory=512m",
        "--memory-swap=512m",
        "--cpus=1",
        "--pids-limit=64",
        "--ulimit",
        "fsize=10485760:10485760",
        "-v",
        f"{run_dir / 'in'}:/in:ro",
        "-v",
        f"{run_dir / 'output.json'}:/out/output.json:rw",
        "-v",
        f"{run_dir / 'logs.jsonl'}:/out/logs.jsonl:rw",
        _VALID_IMAGE_ID,
    ]
    assert "--rm" not in argv
    assert all("docker.sock" not in token for token in argv)
    assert argv[-1] == _VALID_IMAGE_ID

    # Custom resource overrides keep --memory-swap locked to --memory and preserve flag order.
    custom_config = DockerSandboxConfig(
        image_ref="faren-sandbox:abc1234",
        expected_image_id=_VALID_IMAGE_ID,
        run_base_dir=run_base_dir,
        memory="256m",
        cpus="0.5",
        pids_limit=32,
        fsize_bytes=1_048_576,
        tmpfs_size="32m",
        max_stdio_bytes=16_384,
        docker_bin="/usr/local/bin/docker",
    )
    custom_argv = build_docker_argv(
        container_name="faren-sb-run_custom-2.0",
        verified_image_id=_VALID_IMAGE_ID,
        run_dir=run_dir,
        config=custom_config,
    )
    assert custom_argv[0] == "/usr/local/bin/docker"
    assert "--memory=256m" in custom_argv
    assert "--memory-swap=256m" in custom_argv
    assert "--cpus=0.5" in custom_argv
    assert "--pids-limit=32" in custom_argv
    assert "/tmp:rw,noexec,nosuid,size=32m" in custom_argv
    assert "fsize=1048576:1048576" in custom_argv
    assert "--rm" not in custom_argv
    assert custom_argv[-1] == _VALID_IMAGE_ID


def test_build_docker_argv_rejects_mutable_tag_or_invalid_container_name(tmp_path: Path) -> None:
    """Mutable image tags, malformed IDs, bad container names, and unsafe run_dirs raise."""
    run_base_dir = tmp_path / "runs"
    run_dir = run_base_dir / "faren-sb-run_1"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)

    invalid_image_ids: list[str] = [
        "faren-sandbox:latest",
        "faren-sandbox:dev",
        f"faren-sandbox@{_VALID_IMAGE_ID}",
        "",
        "   ",
        "sha256:",
        "sha256:" + "a" * 63,
        "sha256:" + "a" * 65,
        "sha256:" + "A" * 64,
        "sha256:" + "g" * 64,
        _VALID_IMAGE_ID + "\n",
        " " + _VALID_IMAGE_ID,
    ]
    for bad_id in invalid_image_ids:
        with pytest.raises(ValueError, match="Image ID"):
            validate_image_id(bad_id)
        with pytest.raises(ValueError, match="Image ID"):
            build_docker_argv(
                container_name="faren-sb-run_1",
                verified_image_id=bad_id,
                run_dir=run_dir,
                config=config,
            )

    assert validate_image_id(_VALID_IMAGE_ID) == _VALID_IMAGE_ID

    invalid_container_names: list[str] = [
        "",
        "   ",
        "--privileged",
        "evil-container",
        "run_1",
        "faren-sb-",
        "faren-sb--flag",
        "faren-sb-.hidden",
        "faren-sb-_leading",
        "faren-sb-bad name",
        "faren-sb-a/b",
        "faren-sb-a..b",
        "faren-sb-a:b",
        "faren-sb-run_1\n",
        "faren-sb-" + "a" * 120,
        "faren-sb-türkçe",
    ]
    for bad_name in invalid_container_names:
        with pytest.raises(ValueError, match="container"):
            build_docker_argv(
                container_name=bad_name,
                verified_image_id=_VALID_IMAGE_ID,
                run_dir=run_dir,
                config=config,
            )

    for bad_run_id in ("", "   ", "-flag", "bad name", "../escape", "a..b", "a/b", "a" * 120):
        with pytest.raises(ValueError, match="run_id"):
            build_container_name(bad_run_id)

    # Relative run_dir, filesystem root, traversal, or colon (Docker -v delimiter) must fail.
    for bad_run_dir in (
        Path("relative/run_1"),
        Path("/"),
        tmp_path / ".." / "escape",
        tmp_path / "dir:with:colon",
    ):
        with pytest.raises(ValueError, match="run_dir"):
            build_docker_argv(
                container_name="faren-sb-run_1",
                verified_image_id=_VALID_IMAGE_ID,
                run_dir=bad_run_dir,
                config=config,
            )

    # Defense-in-depth: verified_image_id must match config.expected_image_id when pinned.
    pinned_config = DockerSandboxConfig(
        run_base_dir=run_base_dir,
        expected_image_id=_VALID_IMAGE_ID,
    )
    with pytest.raises(ValueError, match="expected_image_id"):
        build_docker_argv(
            container_name="faren-sb-run_1",
            verified_image_id=_OTHER_IMAGE_ID,
            run_dir=run_dir,
            config=pinned_config,
        )


def test_compute_instance_label_is_deterministic_and_distinct_per_base_dir(tmp_path: Path) -> None:
    """Two distinct base directories produce distinct, deterministic 12-char lowercase hex IDs."""
    dir_a = tmp_path / "instance-a"
    dir_b = tmp_path / "instance-b"
    dir_a.mkdir()
    symlink_a = tmp_path / "instance-a-link"
    symlink_a.symlink_to(dir_a)

    label_a = compute_instance_label(dir_a)
    label_a_again = compute_instance_label(dir_a / ".")
    label_a_symlink = compute_instance_label(symlink_a)
    label_b = compute_instance_label(dir_b)

    assert re.fullmatch(r"[0-9a-f]{12}", label_a)
    assert re.fullmatch(r"[0-9a-f]{12}", label_b)
    expected_a = hashlib.sha256(str(dir_a.resolve()).encode("utf-8")).hexdigest()[:12]
    assert label_a == expected_a
    assert label_a == label_a_again
    assert label_a == label_a_symlink
    assert label_a != label_b


def test_docker_sandbox_config_immutability_validation_and_from_env(tmp_path: Path) -> None:
    """DockerSandboxConfig is frozen, forbids extras, validates bounds, and honors env vars."""
    assert FAREN_DOCKER_BIN_ENV == "FAREN_DOCKER_BIN"
    assert SANDBOX_LABEL_KEY == "faren.sandbox"
    assert SANDBOX_INSTANCE_LABEL_KEY == "faren.sandbox.instance"
    assert CONTAINER_UID_GID == "10001:10001"
    assert DEFAULT_DOCKER_MEMORY == "512m"
    assert DEFAULT_DOCKER_CPUS == "1"
    assert DEFAULT_DOCKER_PIDS_LIMIT == 64
    assert DEFAULT_DOCKER_FSIZE_BYTES == 10_485_760
    assert DEFAULT_STDIO_CAPTURE_BYTES == 65_536

    run_base_dir = tmp_path / "runs"
    cfg = DockerSandboxConfig(run_base_dir=run_base_dir)

    # Frozen model rejects mutation; extra="forbid" rejects unknown keys.
    with pytest.raises(ValidationError):
        cfg.memory = "1g"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        DockerSandboxConfig(run_base_dir=run_base_dir, unknown_field="nope")  # type: ignore[call-arg]

    # Round-trip serialization preserves derived instance_id cleanly.
    round_tripped = DockerSandboxConfig.model_validate(cfg.model_dump())
    assert round_tripped == cfg

    # from_env reads FAREN_SANDBOX_IMAGE, FAREN_SANDBOX_IMAGE_DIGEST, and FAREN_DOCKER_BIN.
    from_env_cfg = DockerSandboxConfig.from_env(
        run_base_dir,
        env={
            FAREN_SANDBOX_IMAGE_ENV: " faren-sandbox:deadbeef ",
            FAREN_SANDBOX_IMAGE_DIGEST_ENV: f" {_VALID_IMAGE_ID} ",
            FAREN_DOCKER_BIN_ENV: " /custom/bin/docker ",
        },
    )
    assert from_env_cfg.image_ref == "faren-sandbox:deadbeef"
    assert from_env_cfg.expected_image_id == _VALID_IMAGE_ID
    assert from_env_cfg.docker_bin == "/custom/bin/docker"
    assert from_env_cfg.instance_id == compute_instance_label(run_base_dir)

    # Blank/absent env vars fall back to safe defaults; explicit kwargs override env.
    default_env_cfg = DockerSandboxConfig.from_env(
        run_base_dir,
        env={
            FAREN_SANDBOX_IMAGE_ENV: "   ",
            FAREN_SANDBOX_IMAGE_DIGEST_ENV: "",
            FAREN_DOCKER_BIN_ENV: "",
        },
    )
    assert default_env_cfg.image_ref == f"{DEFAULT_SANDBOX_IMAGE_REPO}:latest"
    assert default_env_cfg.expected_image_id is None
    assert default_env_cfg.docker_bin == "docker"

    override_env_cfg = DockerSandboxConfig.from_env(
        run_base_dir,
        env={
            FAREN_SANDBOX_IMAGE_ENV: "faren-sandbox:from-env",
            FAREN_SANDBOX_IMAGE_DIGEST_ENV: _VALID_IMAGE_ID,
            FAREN_DOCKER_BIN_ENV: "/from-env/docker",
        },
        image_ref="faren-sandbox:override",
        expected_image_id=_OTHER_IMAGE_ID,
        docker_bin="/override/docker",
    )
    assert override_env_cfg.image_ref == "faren-sandbox:override"
    assert override_env_cfg.expected_image_id == _OTHER_IMAGE_ID
    assert override_env_cfg.docker_bin == "/override/docker"

    # Invalid digest in env fails fast with ValidationError.
    with pytest.raises(ValidationError):
        DockerSandboxConfig.from_env(
            run_base_dir,
            env={FAREN_SANDBOX_IMAGE_DIGEST_ENV: "faren-sandbox:latest"},
        )

    # Rejects dangerous / invalid config fields that flow into docker CLI arguments.
    invalid_kwargs_cases: list[dict[str, Any]] = [
        {"expected_image_id": "faren-sandbox:latest"},
        {"memory": "0m"},
        {"memory": "-512m"},
        {"memory": "512m --privileged"},
        {"cpus": "0"},
        {"cpus": "0.0"},
        {"cpus": "-1"},
        {"cpus": "nan"},
        {"cpus": "1 --privileged"},
        {"tmpfs_size": "64m,exec"},
        {"tmpfs_size": "64b"},
        {"tmpfs_size": "0m"},
        {"pids_limit": 0},
        {"pids_limit": True},
        {"fsize_bytes": 0},
        {"fsize_bytes": True},
        {"max_stdio_bytes": 0},
        {"max_stdio_bytes": True},
        {"image_ref": ""},
        {"image_ref": "-evil"},
        {"image_ref": "bad image"},
        {"docker_bin": ""},
        {"docker_bin": "   "},
        {"docker_bin": "-evil"},
        {"docker_bin": "docker\n"},
        {"instance_id": ""},
        {"instance_id": "bad label"},
        {"instance_id": "a=b"},
        {"instance_id": "--flag"},
        {"run_base_dir": ""},
        {"run_base_dir": "   "},
    ]
    for invalid_kwargs in invalid_kwargs_cases:
        params: dict[str, Any] = {"run_base_dir": run_base_dir, **invalid_kwargs}
        with pytest.raises(ValidationError):
            DockerSandboxConfig(**params)


def _make_nested_bundle_and_reader() -> tuple[SnapshotBundle, SnapshotReader, bytes, bytes]:
    html_bytes = "<h1>Burslar</h1><p>Merhaba Dünya</p>".encode()
    xhr_bytes = json.dumps({"items": [{"id": "xhr-1", "title": "Merit Grant"}]}).encode("utf-8")
    xhr = CapturedXHR(
        url="https://example.org/api/v1/items.json",
        method="POST",
        status_code=200,
        content_type="application/json; charset=utf-8",
        body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
        raw_bytes_path="xhr/api/v1/items.json",
    )
    doc = SnapshotDoc(
        url="https://example.org/announcements/2026",
        content_type="text/html; charset=utf-8",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="pages/2026/doc_000.html",
        captured_xhr=[xhr],
    )
    bundle = SnapshotBundle(
        bundle_id="bnd_stage_001",
        source_id="src_stage_001",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[doc],
    )
    reader = SnapshotReader.from_mapping(
        bundle,
        {
            "pages/2026/doc_000.html": html_bytes,
            "xhr/api/v1/items.json": xhr_bytes,
        },
    )
    return bundle, reader, html_bytes, xhr_bytes


def test_prepare_run_dir_sets_adr001_r2_permissions_and_writes_manifest(tmp_path: Path) -> None:
    """prepare_run_dir sets ADR-001 R2 modes despite strict umask and writes spec §3.2 manifest."""
    assert MANIFEST_SCHEMA_VERSION == 1
    assert RUN_DIR_MODE == 0o700
    assert IN_DIR_MODE == 0o755
    assert IN_FILE_MODE == 0o644
    assert OUT_FILE_MODE == 0o666

    bundle, reader, html_bytes, xhr_bytes = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    extractor_source = (
        "def extract(reader, log):\n"
        '    log("info", "ok")\n'
        '    return [{"url": reader.bundle.documents[0].url}]\n'
    )

    # Set the strictest possible process umask (0o077) to prove explicit os.chmod is applied
    # to every created directory and file so UID 10001 access never depends on host umask.
    previous_umask = os.umask(0o077)
    try:
        staged = prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_stage_001",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=reader,
            max_records=250,
        )
    finally:
        os.umask(previous_umask)

    try:
        assert isinstance(staged, StagedRunDir)
        assert staged.run_dir.parent == run_base_dir.resolve()
        assert staged.run_dir.name.startswith(f"{CONTAINER_NAME_PREFIX}run_stage_001")
        assert staged.in_dir == staged.run_dir / "in"
        assert staged.files_dir == staged.in_dir / "files"
        assert staged.manifest_path == staged.in_dir / "manifest.json"
        assert staged.extractor_path == staged.in_dir / "extractor.py"
        assert staged.output_path == staged.run_dir / "output.json"
        assert staged.logs_path == staged.run_dir / "logs.jsonl"

        with pytest.raises(FrozenInstanceError):
            staged.run_dir = tmp_path  # type: ignore[misc]

        # ADR-001 R2 permissions on run_dir, /in tree, snapshot files, and pre-created /out files.
        staged_doc_path = staged.files_dir / "pages" / "2026" / "doc_000.html"
        staged_xhr_path = staged.files_dir / "xhr" / "api" / "v1" / "items.json"

        assert stat.S_IMODE(staged.run_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(staged.in_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE(staged.files_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "pages").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "pages" / "2026").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "xhr").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "xhr" / "api").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "xhr" / "api" / "v1").stat().st_mode) == 0o755

        assert stat.S_IMODE(staged.manifest_path.stat().st_mode) == 0o644
        assert stat.S_IMODE(staged.extractor_path.stat().st_mode) == 0o644
        assert stat.S_IMODE(staged_doc_path.stat().st_mode) == 0o644
        assert stat.S_IMODE(staged_xhr_path.stat().st_mode) == 0o644

        assert stat.S_IMODE(staged.output_path.stat().st_mode) == 0o666
        assert stat.S_IMODE(staged.logs_path.stat().st_mode) == 0o666
        assert staged.output_path.read_bytes() == b""
        assert staged.logs_path.read_bytes() == b""

        # Staged file payloads match verbatim.
        assert staged.extractor_path.read_text(encoding="utf-8") == extractor_source
        assert staged_doc_path.read_bytes() == html_bytes
        assert staged_xhr_path.read_bytes() == xhr_bytes

        # manifest.json matches spec §3.2 and container harness schema verbatim.
        manifest = json.loads(staged.manifest_path.read_text(encoding="utf-8"))
        assert manifest == {
            "schema_version": 1,
            "bundle_id": "bnd_stage_001",
            "source_id": "src_stage_001",
            "fetched_at": "2026-12-09T22:00:00.000000Z",
            "documents": [
                {
                    "url": "https://example.org/announcements/2026",
                    "content_type": "text/html; charset=utf-8",
                    "status_code": 200,
                    "sha256": hashlib.sha256(html_bytes).hexdigest(),
                    "raw_bytes_path": "pages/2026/doc_000.html",
                    "captured_xhr": [
                        {
                            "url": "https://example.org/api/v1/items.json",
                            "method": "POST",
                            "status_code": 200,
                            "content_type": "application/json; charset=utf-8",
                            "body_sha256": hashlib.sha256(xhr_bytes).hexdigest(),
                            "raw_bytes_path": "xhr/api/v1/items.json",
                        }
                    ],
                }
            ],
            "max_records": 250,
        }

        # Staged run_dir integrates directly with build_docker_argv mount validation.
        config = DockerSandboxConfig(run_base_dir=run_base_dir)
        argv = build_docker_argv(
            container_name=build_container_name("run_stage_001"),
            verified_image_id=_VALID_IMAGE_ID,
            run_dir=staged.run_dir,
            config=config,
        )
        assert f"{staged.in_dir}:/in:ro" in argv
        assert f"{staged.output_path}:/out/output.json:rw" in argv
        assert f"{staged.logs_path}:/out/logs.jsonl:rw" in argv
    finally:
        cleanup_run_dir(staged.run_dir)

    assert not staged.run_dir.exists()
    # Second cleanup call on already-removed path is an idempotent best-effort no-op.
    cleanup_run_dir(staged.run_dir)


def test_prepare_run_dir_cleans_up_on_staging_failure_and_validates_inputs(tmp_path: Path) -> None:
    """Staging failures clean up partial run_dirs; bad paths, inputs, and symlinks are blocked."""
    bundle, reader, html_bytes, xhr_bytes = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    extractor_source = "def extract(reader, log):\n    return []\n"

    # 1. Missing snapshot bytes during copy (after first doc already staged) cleans up run_dir.
    incomplete_reader = SnapshotReader.from_mapping(
        bundle,
        {"pages/2026/doc_000.html": html_bytes},
    )
    with pytest.raises(FileNotFoundError):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_missing_xhr",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=incomplete_reader,
            max_records=100,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 2. Traversal raw_bytes_path (via model_construct) is rejected and cleaned up.
    escape_marker = tmp_path / "escaped.txt"
    for bad_rel_path in ("../escaped.txt", "/etc/passwd", "nested\\evil.bin", "a/../b.bin"):
        bad_doc = SnapshotDoc.model_construct(
            url="https://example.org/evil",
            content_type="text/html",
            status_code=200,
            sha256="a" * 64,
            raw_bytes_path=bad_rel_path,
            captured_xhr=[],
        )
        bad_bundle = SnapshotBundle.model_construct(
            bundle_id="bnd_evil",
            source_id="src_evil",
            fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
            documents=[bad_doc],
        )
        raw_reader = SnapshotReader(bundle=bundle, bytes_loader=lambda _p: b"data")
        object.__setattr__(raw_reader, "_bundle", bad_bundle)
        with pytest.raises(ValueError, match="raw_bytes_path"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id="run_bad_path",
                extractor_source=extractor_source,
                bundle=bad_bundle,
                reader=raw_reader,
                max_records=100,
            )
    assert not escape_marker.exists()
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 3. Conflicting file vs directory path in bundle fails cleanly and removes partial run_dir.
    conflict_xhr = CapturedXHR(
        url="https://example.org/api/conflict.json",
        method="GET",
        status_code=200,
        content_type="application/json",
        body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
        raw_bytes_path="shared/node/child.json",
    )
    conflict_doc = SnapshotDoc(
        url="https://example.org/conflict",
        content_type="text/html",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/node",
        captured_xhr=[conflict_xhr],
    )
    conflict_bundle = SnapshotBundle(
        bundle_id="bnd_conflict",
        source_id="src_conflict",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[conflict_doc],
    )
    conflict_reader = SnapshotReader.from_mapping(
        conflict_bundle,
        {"shared/node": html_bytes, "shared/node/child.json": xhr_bytes},
    )
    with pytest.raises(ValueError, match="conflicts"):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_conflict",
            extractor_source=extractor_source,
            bundle=conflict_bundle,
            reader=conflict_reader,
            max_records=100,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Reverse conflict (directory created first, then file targeting same path) also fails cleanly.
    rev_xhr = CapturedXHR(
        url="https://example.org/api/rev-conflict.json",
        method="GET",
        status_code=200,
        content_type="application/json",
        body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
        raw_bytes_path="shared/node",
    )
    rev_doc = SnapshotDoc(
        url="https://example.org/rev-conflict",
        content_type="text/html",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/node/child.html",
        captured_xhr=[rev_xhr],
    )
    rev_bundle = SnapshotBundle(
        bundle_id="bnd_rev_conflict",
        source_id="src_rev_conflict",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[rev_doc],
    )
    rev_reader = SnapshotReader.from_mapping(
        rev_bundle,
        {"shared/node/child.html": html_bytes, "shared/node": xhr_bytes},
    )
    with pytest.raises(ValueError, match="conflicts"):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_rev_conflict",
            extractor_source=extractor_source,
            bundle=rev_bundle,
            reader=rev_reader,
            max_records=100,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 4. Invalid run_id, extractor_source, max_records, mismatched reader, or bad run_base_dir.
    for bad_run_id in ("", "   ", "-flag", "../escape", "a/b", "a..b", "bad:id"):
        with pytest.raises(ValueError, match="run_id"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id=bad_run_id,
                extractor_source=extractor_source,
                bundle=bundle,
                reader=reader,
                max_records=10,
            )

    for bad_source in ("", "   ", "def extract(r, l):\n    return []\x00"):
        with pytest.raises(ValueError, match="extractor_source"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id="run_bad_src",
                extractor_source=bad_source,
                bundle=bundle,
                reader=reader,
                max_records=10,
            )

    for bad_max_records in (0, -5, True):
        with pytest.raises(ValueError, match="max_records"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id="run_bad_max",
                extractor_source=extractor_source,
                bundle=bundle,
                reader=reader,
                max_records=bad_max_records,
            )

    other_bundle = bundle.model_copy(update={"bundle_id": "bnd_other"})
    other_reader = SnapshotReader.from_mapping(
        other_bundle,
        {
            "pages/2026/doc_000.html": html_bytes,
            "xhr/api/v1/items.json": xhr_bytes,
        },
    )
    with pytest.raises(ValueError, match="reader"):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_mismatch",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=other_reader,
            max_records=10,
        )

    with pytest.raises(ValueError, match="run_base_dir"):
        prepare_run_dir(
            run_base_dir=tmp_path / "dir:with:colon",
            run_id="run_bad_base",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=reader,
            max_records=10,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 5. Two calls with the same run_id allocate distinct unique faren-sb-* folders without clobber.
    staged_a = prepare_run_dir(
        run_base_dir=run_base_dir,
        run_id="run_dup",
        extractor_source=extractor_source,
        bundle=bundle,
        reader=reader,
        max_records=10,
    )
    staged_b = prepare_run_dir(
        run_base_dir=run_base_dir,
        run_id="run_dup",
        extractor_source=extractor_source,
        bundle=bundle,
        reader=reader,
        max_records=10,
    )
    try:
        assert staged_a.run_dir != staged_b.run_dir
        assert staged_a.run_dir.name.startswith("faren-sb-run_dup")
        assert staged_b.run_dir.name.startswith("faren-sb-run_dup")
        assert staged_a.manifest_path.is_file()
        assert staged_b.manifest_path.is_file()
    finally:
        cleanup_run_dir(staged_a.run_dir)
        cleanup_run_dir(staged_b.run_dir)

    # 6. Deduplicated shared raw_bytes_path across doc and captured_xhr stages cleanly.
    shared_xhr = CapturedXHR(
        url="https://example.org/api/shared.bin",
        method="GET",
        status_code=200,
        content_type="text/html; charset=utf-8",
        body_sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/body.bin",
    )
    shared_doc = SnapshotDoc(
        url="https://example.org/shared",
        content_type="text/html; charset=utf-8",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/body.bin",
        captured_xhr=[shared_xhr],
    )
    shared_bundle = SnapshotBundle(
        bundle_id="bnd_shared",
        source_id="src_shared",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[shared_doc],
    )
    shared_reader = SnapshotReader.from_mapping(shared_bundle, {"shared/body.bin": html_bytes})
    staged_shared = prepare_run_dir(
        run_base_dir=run_base_dir,
        run_id="run_shared",
        extractor_source=extractor_source,
        bundle=shared_bundle,
        reader=shared_reader,
        max_records=10,
    )
    try:
        staged_shared_file = staged_shared.files_dir / "shared" / "body.bin"
        assert staged_shared_file.read_bytes() == html_bytes
        assert stat.S_IMODE(staged_shared_file.stat().st_mode) == 0o644
    finally:
        cleanup_run_dir(staged_shared.run_dir)

    # 7. cleanup_run_dir refuses to follow a symlink pointing to an external directory.
    external_dir = tmp_path / "do_not_delete"
    external_dir.mkdir()
    sentinel = external_dir / "keep.txt"
    sentinel.write_text("safe", encoding="utf-8")
    symlink_dir = run_base_dir / "faren-sb-symlink"
    symlink_dir.symlink_to(external_dir)
    cleanup_run_dir(symlink_dir)
    assert external_dir.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "safe"
