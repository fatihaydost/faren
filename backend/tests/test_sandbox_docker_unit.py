"""L1 unit tests for DockerSandboxConfig and pure ADR-001 build_docker_argv."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.sandbox.docker_config import (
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
