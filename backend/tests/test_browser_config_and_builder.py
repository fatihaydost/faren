"""L1 tests for the faren-browser image artifacts, docker argv builder, control models and CLI."""

from __future__ import annotations

import ast
import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.__main__ import main, parse_args
from faren.browser.config import (
    BROWSER_IMAGE_ID_FILENAME,
    BROWSER_INSTANCE_LABEL_KEY,
    BROWSER_LABEL,
    DEFAULT_BROWSER_CPUS,
    DEFAULT_BROWSER_MEMORY,
    DEFAULT_BROWSER_PIDS_LIMIT,
    DEFAULT_RECYCLE_EVERY_PAGES,
    FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV,
    FAREN_BROWSER_IMAGE_DIGEST_ENV,
    MAX_CONTROL_REPLY_BYTES,
    BrowserCapturedXHRPayload,
    BrowserControlRequest,
    BrowserErrorReply,
    BrowserFetchCommand,
    BrowserFetchReply,
    BrowserHealthReply,
    BrowserHelloMessage,
    BrowserRunnerConfig,
    build_browser_container_name,
    build_browser_docker_run_argv,
    bundled_seccomp_profile_path,
    compute_browser_instance_id,
    parse_allow_no_sandbox_env,
)
from faren.browser.image_builder import (
    BROWSER_IMAGE_DIR,
    DEFAULT_BROWSER_IMAGE_REPO,
    BrowserImageBuildError,
    BuiltBrowserImage,
    build_browser_image,
    resolve_browser_image_id,
)

_IMAGE_ID = "sha256:" + "b" * 64
_HEX64 = "c" * 64


def _golden_prefix(run_dir: Path, instance_id: str) -> list[str]:
    return [
        "docker",
        "run",
        "-d",
        "--init",
        "--pull=never",
        "--name",
        "faren-br-boot1",
        "--label",
        "faren.browser=1",
        "--label",
        f"faren.browser.instance={instance_id}",
        "--log-driver=none",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
    ]


def _golden_suffix(run_dir: Path) -> list[str]:
    return [
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,size=128m",
        "--shm-size=256m",
        "--user",
        "10001:10001",
        "--memory=1g",
        "--memory-swap=1g",
        "--cpus=1",
        "--pids-limit=256",
    ]


def _golden_mounts(run_dir: Path) -> list[str]:
    return [
        "-v",
        f"{run_dir}/egress.sock:/run/faren/egress.sock",
        "-v",
        f"{run_dir}/control.sock:/run/faren/control.sock",
        "-v",
        f"{run_dir}/token:/run/faren/token:ro",
        _IMAGE_ID,
    ]


def test_browser_constants_match_adr_amendment_2() -> None:
    assert BROWSER_LABEL == "faren.browser=1"
    assert BROWSER_INSTANCE_LABEL_KEY == "faren.browser.instance"
    assert BROWSER_IMAGE_ID_FILENAME == "browser_image_id"
    assert FAREN_BROWSER_IMAGE_DIGEST_ENV == "FAREN_BROWSER_IMAGE_DIGEST"
    assert FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV == "FAREN_BROWSER_ALLOW_NO_SANDBOX"
    assert MAX_CONTROL_REPLY_BYTES == 16 * 1024 * 1024
    assert DEFAULT_RECYCLE_EVERY_PAGES == 25
    assert DEFAULT_BROWSER_MEMORY == "1g"
    assert DEFAULT_BROWSER_CPUS == "1"
    assert DEFAULT_BROWSER_PIDS_LIMIT == 256


def test_browser_docker_argv_golden_sandboxed_mode_with_init_and_minimal_seccomp(
    tmp_path: Path,
) -> None:
    run_base = tmp_path / "browser"
    run_dir = run_base / "boot1"
    config = BrowserRunnerConfig(run_base_dir=run_base)
    instance_id = compute_browser_instance_id(run_base)
    assert config.instance_id == instance_id
    assert re.fullmatch(r"[0-9a-f]{12}", instance_id)
    assert config.allow_no_sandbox is False
    assert config.sandbox_mode == "sandboxed"

    argv = build_browser_docker_run_argv(
        container_name=build_browser_container_name("boot1"),
        verified_image_id=_IMAGE_ID,
        browser_run_dir=run_dir,
        config=config,
    )
    seccomp = bundled_seccomp_profile_path()
    assert seccomp.is_file()
    assert seccomp.name == "chrome-seccomp.json"
    expected = (
        _golden_prefix(run_dir, instance_id)
        + [f"--security-opt=seccomp={seccomp}"]
        + _golden_suffix(run_dir)
        + _golden_mounts(run_dir)
    )
    assert argv == expected
    assert "-e" not in argv
    assert not any("NO_SANDBOX" in part for part in argv)
    assert "--privileged" not in argv
    assert not any("SYS_ADMIN" in part for part in argv)
    assert not any("docker.sock" in part for part in argv)
    assert "--rm" not in argv

    # Image IDs must be strict immutable sha256 digests; mutable tags are refused.
    for bad_image in ("faren-browser:latest", "sha256:" + "B" * 64, "sha256:abc", ""):
        with pytest.raises(ValueError):
            build_browser_docker_run_argv(
                container_name="faren-br-boot1",
                verified_image_id=bad_image,
                browser_run_dir=run_dir,
                config=config,
            )
    # Mount sources must be absolute and safe for Docker -v syntax.
    for bad_dir in (Path("relative/dir"), Path("/tmp/a:b"), Path("/tmp/x/../y")):
        with pytest.raises(ValueError):
            build_browser_docker_run_argv(
                container_name="faren-br-boot1",
                verified_image_id=_IMAGE_ID,
                browser_run_dir=bad_dir,
                config=config,
            )
    for bad_name in ("faren-sb-boot1", "faren-br-", "faren-br-../x", "--rm"):
        with pytest.raises(ValueError):
            build_browser_docker_run_argv(
                container_name=bad_name,
                verified_image_id=_IMAGE_ID,
                browser_run_dir=run_dir,
                config=config,
            )


def test_browser_docker_argv_golden_fallback_mode_omits_custom_seccomp(tmp_path: Path) -> None:
    run_base = tmp_path / "browser"
    run_dir = run_base / "boot1"
    config = BrowserRunnerConfig(run_base_dir=run_base, allow_no_sandbox=True)
    assert config.sandbox_mode == "no_sandbox_fallback"
    argv = build_browser_docker_run_argv(
        container_name="faren-br-boot1",
        verified_image_id=_IMAGE_ID,
        browser_run_dir=run_dir,
        config=config,
    )
    expected = (
        _golden_prefix(run_dir, config.instance_id)
        + _golden_suffix(run_dir)
        + ["-e", "FAREN_BROWSER_NO_SANDBOX=1"]
        + _golden_mounts(run_dir)
    )
    assert argv == expected
    assert not any(part.startswith("--security-opt=seccomp") for part in argv)
    assert "--security-opt=no-new-privileges" in argv

    # The sandboxed argv differs ONLY by the seccomp flag and the no-sandbox env pair.
    sandboxed = build_browser_docker_run_argv(
        container_name="faren-br-boot1",
        verified_image_id=_IMAGE_ID,
        browser_run_dir=run_dir,
        config=BrowserRunnerConfig(run_base_dir=run_base),
    )
    stripped_sandboxed = [p for p in sandboxed if not p.startswith("--security-opt=seccomp=")]
    stripped_fallback = [p for p in argv if p not in {"-e", "FAREN_BROWSER_NO_SANDBOX=1"}]
    assert stripped_sandboxed == stripped_fallback


def test_parse_allow_no_sandbox_env_requires_explicit_opt_in() -> None:
    assert parse_allow_no_sandbox_env({}) is False
    assert parse_allow_no_sandbox_env({FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV: "1"}) is True
    assert parse_allow_no_sandbox_env({FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV: " 1 "}) is True
    for value in ("", "0", "true", "yes", "on", "2", "TRUE"):
        assert parse_allow_no_sandbox_env({FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV: value}) is False


def test_chrome_seccomp_json_allows_only_named_additions_and_restricts_socket_domains() -> None:
    profile = json.loads(bundled_seccomp_profile_path().read_text(encoding="utf-8"))
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    assert set(profile) == {"defaultAction", "defaultErrnoRet", "architectures", "syscalls"}

    allowed: set[str] = set()
    socket_rules: list[dict[str, Any]] = []
    for rule in profile["syscalls"]:
        assert rule["action"] == "SCMP_ACT_ALLOW"
        if "socket" in rule["names"]:
            assert rule["names"] == ["socket"], "socket must only appear in arg-filtered rules"
            socket_rules.append(rule)
        else:
            assert "args" not in rule
        allowed.update(rule["names"])

    assert len(allowed) == 282
    for required in ("clone", "clone3", "unshare", "chroot"):
        assert required in allowed
    for forbidden in (
        "setns",
        "pivot_root",
        "socketcall",
        "mount",
        "umount2",
        "ptrace",
        "bpf",
        "keyctl",
        "add_key",
        "request_key",
        "io_uring_setup",
        "io_uring_enter",
        "userfaultfd",
        "perf_event_open",
        "kexec_load",
        "init_module",
        "finit_module",
    ):
        assert forbidden not in allowed, f"{forbidden} must be denied by chrome-seccomp.json"

    domains: set[int] = set()
    for rule in socket_rules:
        assert len(rule["args"]) == 1
        arg = rule["args"][0]
        assert arg["index"] == 0
        assert arg["op"] == "SCMP_CMP_EQ"
        domains.add(arg["value"])
    assert domains == {1, 2, 10}
    assert len(socket_rules) == 3


def test_browser_control_models_reject_extra_fields_and_invalid_schemes() -> None:
    hello = BrowserHelloMessage.model_validate(
        {"op": "hello", "token": _HEX64, "sandbox_mode": "sandboxed"}
    )
    assert hello.sandbox_mode == "sandboxed"
    with pytest.raises(ValidationError):
        BrowserHelloMessage.model_validate(
            {"op": "hello", "token": _HEX64, "sandbox_mode": "sandboxed", "extra": 1}
        )
    with pytest.raises(ValidationError):
        BrowserHelloMessage.model_validate(
            {"op": "hello", "token": _HEX64, "sandbox_mode": "unavailable"}
        )

    fetch = BrowserFetchCommand.model_validate(
        {"id": "f1", "op": "fetch", "url": "https://example.com/list"}
    )
    assert fetch.ignore_https_errors is False
    assert fetch.max_xhr_items == 16
    assert fetch.max_xhr_item_bytes == 1024 * 1024
    assert fetch.max_xhr_total_bytes == 4 * 1024 * 1024
    assert fetch.actions == ()

    with_actions = BrowserFetchCommand.model_validate(
        {
            "id": "f2",
            "op": "fetch",
            "url": "http://example.com/",
            "actions": [{"action": "click", "selector": "#more"}],
        }
    )
    assert with_actions.actions[0].action == "click"

    for bad_url in (
        "file:///etc/passwd",
        "chrome://settings",
        "data:text/html,<b>x</b>",
        "javascript:alert(1)",
        "ftp://example.com/",
        "https://",
        "",
    ):
        with pytest.raises(ValidationError):
            BrowserFetchCommand.model_validate({"id": "f3", "op": "fetch", "url": bad_url})
    with pytest.raises(ValidationError):
        BrowserFetchCommand.model_validate(
            {"id": "f4", "op": "fetch", "url": "https://example.com/", "evil": True}
        )
    with pytest.raises(ValidationError):
        BrowserFetchCommand.model_validate(
            {"id": "f5", "op": "fetch", "url": "https://example.com/", "max_xhr_items": 1000}
        )
    with pytest.raises(ValidationError):
        BrowserFetchCommand.model_validate(
            {"id": "f6", "op": "fetch", "url": "https://example.com/", "timeout_ms": True}
        )

    request = BrowserControlRequest.validate_python({"id": "h1", "op": "health"})
    assert request.op == "health"
    shutdown = BrowserControlRequest.validate_python({"id": "s1", "op": "shutdown"})
    assert shutdown.op == "shutdown"
    with pytest.raises(ValidationError):
        BrowserControlRequest.validate_python({"id": "x", "op": "exec"})

    xhr = BrowserCapturedXHRPayload.model_validate(
        {
            "url": "https://example.com/api/items",
            "method": "GET",
            "status_code": 200,
            "content_type": "application/json",
            "body_b64": "e30=",
        }
    )
    reply = BrowserFetchReply.model_validate(
        {
            "id": "f1",
            "ok": True,
            "url": "https://example.com/list",
            "status_code": 200,
            "content_type": "text/html",
            "html_b64": "PGI+eDwvYj4=",
            "captured_xhr": [xhr.model_dump()],
            "pages_served": 3,
        }
    )
    assert reply.captured_xhr[0].body_b64 == "e30="
    with pytest.raises(ValidationError):
        BrowserFetchReply.model_validate({**reply.model_dump(), "unexpected": "x"})
    with pytest.raises(ValidationError):
        BrowserFetchReply.model_validate({**reply.model_dump(), "html_b64": "not base64!!"})
    with pytest.raises(ValidationError):
        BrowserFetchReply.model_validate({**reply.model_dump(), "url": "file:///etc/shadow"})
    with pytest.raises(ValidationError):
        BrowserCapturedXHRPayload.model_validate(
            {**xhr.model_dump(), "url": "chrome://gpu"},
        )

    health = BrowserHealthReply.model_validate(
        {"id": "h1", "ok": True, "pages_served": 0, "sandbox_mode": "no_sandbox_fallback"}
    )
    assert health.sandbox_mode == "no_sandbox_fallback"
    with pytest.raises(ValidationError):
        BrowserHealthReply.model_validate(
            {"id": "h1", "ok": True, "pages_served": -1, "sandbox_mode": "sandboxed"}
        )
    error = BrowserErrorReply.model_validate(
        {"id": "f1", "ok": False, "error_code": "navigation_failed", "error": "boom"}
    )
    assert error.ok is False
    with pytest.raises(ValidationError):
        BrowserErrorReply.model_validate(
            {"id": "f1", "ok": True, "error_code": "navigation_failed", "error": "boom"}
        )


def test_browser_image_dockerfile_and_daemon_invariants() -> None:
    dockerfile = (BROWSER_IMAGE_DIR / "Dockerfile").read_text(encoding="utf-8")
    sandbox_from = next(
        line
        for line in (BROWSER_IMAGE_DIR.parents[1] / "sandbox" / "image" / "Dockerfile")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.startswith("FROM ")
    )
    assert re.fullmatch(r"FROM python:3\.12-slim@sha256:[0-9a-f]{64}", sandbox_from)
    assert re.search(rf"^{re.escape(sandbox_from)}$", dockerfile, flags=re.MULTILINE)
    for needle in (
        "HOME=/tmp",
        "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright",
        "PYTHONDONTWRITEBYTECODE=1",
        "PYTHONUNBUFFERED=1",
        "libatomic1",
        "--require-hashes",
        "playwright install chromium --with-deps",
        "rm -rf /var/lib/apt/lists/*",
        "chmod -R a+rX /ms-playwright",
        "license_audit.py",
        "USER 10001:10001",
        'ENTRYPOINT ["python3", "/opt/faren-browser/daemon.py"]',
    ):
        assert needle in dockerfile, needle

    allowlist = json.loads((BROWSER_IMAGE_DIR / "license_allowlist.json").read_text("utf-8"))
    assert {"playwright", "greenlet", "pip"} <= set(allowlist)

    daemon_source = (BROWSER_IMAGE_DIR / "daemon.py").read_text(encoding="utf-8")
    tree = ast.parse(daemon_source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".")[0])
    assert "faren" not in imported
    assert "playwright" in imported
    for needle in (
        "/run/faren/token",
        "/run/faren/egress.sock",
        "/run/faren/control.sock",
        "FAREN_BROWSER_NO_SANDBOX",
        "--proxy-bypass-list=<-loopback>",
        "accept_downloads=False",
        'service_workers="block"',
        'wait_until="domcontentloaded"',
    ):
        assert needle in daemon_source, needle


def test_resolve_browser_image_id_prefers_env_then_persisted_file(tmp_path: Path) -> None:
    assert resolve_browser_image_id(data_dir=tmp_path, env={}) is None
    persisted = tmp_path / BROWSER_IMAGE_ID_FILENAME
    persisted.write_text(f"{_IMAGE_ID}\n", encoding="ascii")
    assert resolve_browser_image_id(data_dir=tmp_path, env={}) == _IMAGE_ID
    env_id = "sha256:" + "d" * 64
    assert (
        resolve_browser_image_id(data_dir=tmp_path, env={FAREN_BROWSER_IMAGE_DIGEST_ENV: env_id})
        == env_id
    )
    with pytest.raises(ValueError):
        resolve_browser_image_id(
            data_dir=tmp_path, env={FAREN_BROWSER_IMAGE_DIGEST_ENV: "faren-browser:latest"}
        )
    persisted.write_text("garbage\n", encoding="ascii")
    with pytest.raises(ValueError):
        resolve_browser_image_id(data_dir=tmp_path, env={})


def test_cli_parses_faren_browser_build_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parsed = parse_args(["browser", "build", "--tag", "faren-browser:test", "--no-cache"])
    assert parsed.command == "browser"
    assert parsed.browser_command == "build"
    assert parsed.tag == "faren-browser:test"
    assert parsed.no_cache is True
    assert parsed.no_persist_id is False

    defaults = parse_args(["browser", "build", "--no-persist-id"])
    assert defaults.tag is None
    assert defaults.no_cache is False
    assert defaults.no_persist_id is True

    with pytest.raises(SystemExit) as exc_info:
        parse_args(["browser"])
    assert exc_info.value.code != 0
    capsys.readouterr()

    monkeypatch.delenv("FAREN_DOCKER_BIN", raising=False)
    monkeypatch.setenv("FAREN_DB_PATH", str(tmp_path / "faren.db"))
    recorded: list[tuple[str, ...]] = []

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
        recorded.append(cmd)
        if cmd[1] == "build":
            return _FakeProc(0, b"ok\n", b"")
        if cmd[1:3] == ("image", "inspect"):
            return _FakeProc(0, f"{_IMAGE_ID}\n".encode(), b"")
        raise AssertionError(f"Unexpected command: {cmd!r}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    built = build_browser_image(tag="faren-browser:unit", no_cache=True)
    assert built == BuiltBrowserImage(tag="faren-browser:unit", image_id=_IMAGE_ID)
    build_cmd = list(recorded[0])
    assert build_cmd[:4] == ["docker", "build", "-f", str(BROWSER_IMAGE_DIR / "Dockerfile")]
    assert "faren-browser:unit" in build_cmd
    assert f"{DEFAULT_BROWSER_IMAGE_REPO}:latest" in build_cmd
    assert "--no-cache" in build_cmd
    # Build context is the faren package root so the shared license audit script is reused.
    assert build_cmd[-1] == str(BROWSER_IMAGE_DIR.parents[1])
    assert list(recorded[1]) == [
        "docker",
        "image",
        "inspect",
        "--format",
        "{{.Id}}",
        "faren-browser:unit",
    ]

    recorded.clear()
    main(["browser", "build", "--tag", "faren-browser:cli"])
    out = capsys.readouterr().out
    assert "faren-browser:cli" in out
    assert _IMAGE_ID in out
    persisted = tmp_path / BROWSER_IMAGE_ID_FILENAME
    assert persisted.read_text(encoding="ascii").strip() == _IMAGE_ID
    assert resolve_browser_image_id(data_dir=tmp_path, env={}) == _IMAGE_ID

    persisted.unlink()
    main(["browser", "build", "--tag", "faren-browser:cli", "--no-persist-id"])
    capsys.readouterr()
    assert not persisted.exists()

    async def _failing_exec(*cmd: str, **kwargs: Any) -> _FakeProc:
        _ = (cmd, kwargs)
        return _FakeProc(1, b"", b"ERROR: license audit failed")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _failing_exec)
    with pytest.raises(BrowserImageBuildError, match="license audit failed"):
        build_browser_image(tag="faren-browser:fail")
    with pytest.raises(SystemExit) as fail_exc:
        main(["browser", "build", "--tag", "faren-browser:fail"])
    assert fail_exc.value.code == 1
    assert "license audit failed" in capsys.readouterr().err

    for bad_tag in ("", "   ", "-evil", "faren browser:bad"):
        with pytest.raises(BrowserImageBuildError):
            build_browser_image(tag=bad_tag)
