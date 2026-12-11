"""faren-browser runner configuration, docker argv builder and control protocol models.

Implements ADR-001 Amendment 2 (§9): ``--network=none`` container with reversed dual
Unix-socket control/egress channels, bundled minimal ``chrome-seccomp.json`` by default, and
an explicit opt-in ``no_sandbox_fallback`` mode that falls back to Docker's default seccomp.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from faren.sandbox.docker_config import validate_image_id
from faren.sources.models import BrowserAction

BROWSER_LABEL_KEY: str = "faren.browser"
BROWSER_LABEL_VALUE: str = "1"
BROWSER_LABEL: str = f"{BROWSER_LABEL_KEY}={BROWSER_LABEL_VALUE}"
BROWSER_INSTANCE_LABEL_KEY: str = "faren.browser.instance"
BROWSER_CONTAINER_NAME_PREFIX: str = "faren-br-"
BROWSER_IMAGE_ID_FILENAME: str = "browser_image_id"
FAREN_BROWSER_IMAGE_DIGEST_ENV: str = "FAREN_BROWSER_IMAGE_DIGEST"
FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV: str = "FAREN_BROWSER_ALLOW_NO_SANDBOX"
FAREN_BROWSER_NO_SANDBOX_CONTAINER_ENV: str = "FAREN_BROWSER_NO_SANDBOX"
BROWSER_CONTAINER_UID_GID: str = "10001:10001"
MAX_CONTROL_REPLY_BYTES: int = 16 * 1024 * 1024
DEFAULT_RECYCLE_EVERY_PAGES: int = 25
DEFAULT_BROWSER_MEMORY: str = "1g"
DEFAULT_BROWSER_CPUS: str = "1"
DEFAULT_BROWSER_PIDS_LIMIT: int = 256
DEFAULT_BROWSER_TMPFS_SIZE: str = "128m"
DEFAULT_BROWSER_SHM_SIZE: str = "256m"
DEFAULT_BROWSER_DOCKER_BIN: str = "docker"

DEFAULT_FETCH_TIMEOUT_MS: int = 30_000
MAX_FETCH_TIMEOUT_MS: int = 120_000
DEFAULT_MAX_XHR_ITEMS: int = 16
MAX_XHR_ITEMS: int = 64
DEFAULT_MAX_XHR_ITEM_BYTES: int = 1024 * 1024
DEFAULT_MAX_XHR_TOTAL_BYTES: int = 4 * 1024 * 1024
MAX_FETCH_ACTIONS: int = 12

CONTAINER_EGRESS_SOCK: str = "/run/faren/egress.sock"
CONTAINER_CONTROL_SOCK: str = "/run/faren/control.sock"
CONTAINER_TOKEN_PATH: str = "/run/faren/token"

BrowserSandboxMode = Literal["sandboxed", "no_sandbox_fallback", "unavailable"]
DaemonSandboxMode = Literal["sandboxed", "no_sandbox_fallback"]

_BOOT_ID_PATTERN: str = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}"
_CONTAINER_NAME_PATTERN: str = rf"faren-br-{_BOOT_ID_PATTERN}"
_INSTANCE_ID_PATTERN: str = r"[0-9a-f]{12}"
_DOCKER_SIZE_PATTERN: str = r"[1-9][0-9]*[bkmgBKMG]?"
_DOCKER_CPUS_PATTERN: str = r"[0-9]+(?:\.[0-9]+)?"
_REQUEST_ID_PATTERN: str = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
_TOKEN_PATTERN: str = r"[A-Za-z0-9_-]{32,256}"
_ERROR_CODE_PATTERN: str = r"[a-z][a-z0-9_]{0,63}"
_HTTP_METHOD_PATTERN: str = r"[A-Z][A-Z0-9_-]{0,31}"
_MAX_URL_CHARS: int = 8_192
_MAX_ERROR_CHARS: int = 4_096
_MAX_CONTENT_TYPE_CHARS: int = 256


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def bundled_seccomp_profile_path() -> Path:
    """Return the absolute path of the bundled minimal ``chrome-seccomp.json`` profile."""
    return Path(__file__).resolve().parent / "image" / "chrome-seccomp.json"


def compute_browser_instance_id(run_base_dir: Path) -> str:
    """Deterministic 12-hex instance label: ``sha256(resolved run_base_dir)[:12]``."""
    if not isinstance(run_base_dir, Path):
        raise TypeError(f"run_base_dir must be a Path, got {type(run_base_dir).__name__}")
    if "\x00" in str(run_base_dir):
        raise ValueError("run_base_dir must not contain NUL bytes")
    canonical = str(run_base_dir.resolve())
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def parse_allow_no_sandbox_env(env: Mapping[str, str] | None = None) -> bool:
    """Return True only for an explicit ``FAREN_BROWSER_ALLOW_NO_SANDBOX=1`` opt-in (D1)."""
    source = os.environ if env is None else env
    raw = source.get(FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV)
    return isinstance(raw, str) and raw.strip() == "1"


def build_browser_container_name(boot_id: str) -> str:
    """Build a validated browser container name ``faren-br-<boot_id>``."""
    return validate_browser_container_name(f"{BROWSER_CONTAINER_NAME_PREFIX}{boot_id}")


def validate_browser_container_name(container_name: str) -> str:
    """Validate a browser container name (``faren-br-<boot_id>``, ASCII, no ``..``)."""
    if (
        not isinstance(container_name, str)
        or ".." in container_name
        or re.fullmatch(_CONTAINER_NAME_PATTERN, container_name, re.ASCII) is None
    ):
        raise ValueError(
            f"Invalid browser container name {container_name!r}; expected "
            f"'{BROWSER_CONTAINER_NAME_PREFIX}<boot_id>' with ASCII [A-Za-z0-9_.-] and no '..'"
        )
    return container_name


def _validate_mount_path(path: Path, what: str) -> Path:
    if not isinstance(path, Path):
        raise TypeError(f"{what} must be a Path, got {type(path).__name__}")
    if not path.is_absolute():
        raise ValueError(f"{what} must be an absolute path: {path!r}")
    if path == path.parent:
        raise ValueError(f"{what} must not be filesystem root: {path!r}")
    if ".." in path.parts:
        raise ValueError(f"{what} must not contain '..' path segments: {path!r}")
    text = str(path)
    if ":" in text or "," in text or _has_control_chars(text):
        raise ValueError(
            f"{what} must not contain ':', ',' or control characters for Docker flags: {path!r}"
        )
    return path


class BrowserRunnerConfig(BaseModel):
    """Immutable configuration for launching the ``faren-browser`` container."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_base_dir: Path
    instance_id: str = ""
    allow_no_sandbox: bool = False
    expected_image_id: str | None = None
    memory: str = DEFAULT_BROWSER_MEMORY
    cpus: str = DEFAULT_BROWSER_CPUS
    pids_limit: int = Field(default=DEFAULT_BROWSER_PIDS_LIMIT, ge=16, le=4096)
    tmpfs_size: str = DEFAULT_BROWSER_TMPFS_SIZE
    shm_size: str = DEFAULT_BROWSER_SHM_SIZE
    recycle_every_pages: int = Field(default=DEFAULT_RECYCLE_EVERY_PAGES, ge=1, le=10_000)
    docker_bin: str = DEFAULT_BROWSER_DOCKER_BIN
    seccomp_profile_path: Path = Field(default_factory=bundled_seccomp_profile_path)

    @field_validator("pids_limit", "recycle_every_pages", "allow_no_sandbox", mode="before")
    @classmethod
    def _reject_bool_integers(cls, value: Any, info: Any) -> Any:
        if info.field_name != "allow_no_sandbox" and isinstance(value, bool):
            raise ValueError("Boolean values are not valid integers")
        if info.field_name == "allow_no_sandbox" and not isinstance(value, bool):
            raise ValueError("allow_no_sandbox must be a strict boolean")
        return value

    @field_validator("memory", "tmpfs_size", "shm_size")
    @classmethod
    def _validate_docker_size(cls, value: str) -> str:
        if re.fullmatch(_DOCKER_SIZE_PATTERN, value, re.ASCII) is None:
            raise ValueError(f"Invalid Docker size {value!r}")
        return value

    @field_validator("cpus")
    @classmethod
    def _validate_cpus(cls, value: str) -> str:
        if re.fullmatch(_DOCKER_CPUS_PATTERN, value, re.ASCII) is None or float(value) <= 0:
            raise ValueError(f"Invalid Docker --cpus value {value!r}")
        return value

    @field_validator("docker_bin")
    @classmethod
    def _validate_docker_bin(cls, value: str) -> str:
        if not value.strip() or value.startswith("-") or _has_control_chars(value):
            raise ValueError(f"Invalid docker_bin {value!r}")
        return value

    @field_validator("expected_image_id")
    @classmethod
    def _validate_expected_image_id(cls, value: str | None) -> str | None:
        return None if value is None else validate_image_id(value)

    @field_validator("seccomp_profile_path")
    @classmethod
    def _validate_seccomp_path(cls, value: Path) -> Path:
        return _validate_mount_path(value, "seccomp_profile_path")

    @model_validator(mode="after")
    def _resolve_instance_id(self) -> BrowserRunnerConfig:
        if not self.instance_id:
            object.__setattr__(self, "instance_id", compute_browser_instance_id(self.run_base_dir))
        elif re.fullmatch(_INSTANCE_ID_PATTERN, self.instance_id, re.ASCII) is None:
            raise ValueError(f"Invalid browser instance_id {self.instance_id!r}")
        return self

    @property
    def sandbox_mode(self) -> DaemonSandboxMode:
        """Configured Chromium sandbox mode (never ``unavailable``; that is a runtime state)."""
        return "no_sandbox_fallback" if self.allow_no_sandbox else "sandboxed"


def build_browser_docker_run_argv(
    *,
    container_name: str,
    verified_image_id: str,
    browser_run_dir: Path,
    config: BrowserRunnerConfig,
) -> list[str]:
    """Build the exact ADR-001 Amendment 2 §3 ``docker run -d`` argv for ``faren-browser``.

    Pure function: never touches the filesystem or spawns processes. In the default
    ``sandboxed`` mode the bundled minimal seccomp profile is passed; in the explicit
    ``no_sandbox_fallback`` mode it is omitted (Docker's stricter default seccomp applies)
    and ``-e FAREN_BROWSER_NO_SANDBOX=1`` is passed instead (C4).
    """
    if not isinstance(config, BrowserRunnerConfig):
        raise TypeError(f"config must be a BrowserRunnerConfig, got {type(config).__name__}")
    name = validate_browser_container_name(container_name)
    image_id = validate_image_id(verified_image_id)
    run_dir = _validate_mount_path(browser_run_dir, "browser_run_dir")
    if config.expected_image_id is not None and image_id != config.expected_image_id:
        raise ValueError(
            f"verified_image_id {image_id!r} does not match "
            f"config.expected_image_id {config.expected_image_id!r}"
        )

    argv: list[str] = [
        config.docker_bin,
        "run",
        "-d",
        "--init",
        "--pull=never",
        "--name",
        name,
        "--label",
        BROWSER_LABEL,
        "--label",
        f"{BROWSER_INSTANCE_LABEL_KEY}={config.instance_id}",
        "--log-driver=none",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
    ]
    if not config.allow_no_sandbox:
        argv.append(f"--security-opt=seccomp={config.seccomp_profile_path}")
    argv.extend(
        [
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,nosuid,size={config.tmpfs_size}",
            f"--shm-size={config.shm_size}",
            "--user",
            BROWSER_CONTAINER_UID_GID,
            f"--memory={config.memory}",
            f"--memory-swap={config.memory}",
            f"--cpus={config.cpus}",
            f"--pids-limit={config.pids_limit}",
        ]
    )
    if config.allow_no_sandbox:
        argv.extend(["-e", f"{FAREN_BROWSER_NO_SANDBOX_CONTAINER_ENV}=1"])
    argv.extend(
        [
            "-v",
            f"{run_dir / 'egress.sock'}:{CONTAINER_EGRESS_SOCK}",
            "-v",
            f"{run_dir / 'control.sock'}:{CONTAINER_CONTROL_SOCK}",
            "-v",
            f"{run_dir / 'token'}:{CONTAINER_TOKEN_PATH}:ro",
            image_id,
        ]
    )
    return argv


# --------------------------------------------------------------------------------------------
# Control protocol (newline-delimited JSON over /run/faren/control.sock, C3)
# --------------------------------------------------------------------------------------------


def _validate_http_url(value: str, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_URL_CHARS:
        raise ValueError(f"{field} must be a non-empty URL of at most {_MAX_URL_CHARS} chars")
    if _has_control_chars(value) or any(ch.isspace() for ch in value):
        raise ValueError(f"{field} must not contain whitespace or control characters")
    parts = urlsplit(value)
    if parts.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"{field} must use http:// or https://, got {parts.scheme!r}")
    if not parts.hostname:
        raise ValueError(f"{field} must include a host")
    return value


def _validate_b64(value: str, field: str) -> str:
    try:
        base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{field} must be valid standard base64") from exc
    return value


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid integers")
    return value


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BrowserHelloMessage(_StrictModel):
    """First frame sent by the daemon after connecting to ``control.sock``."""

    op: Literal["hello"]
    token: str = Field(..., pattern=rf"^{_TOKEN_PATTERN}$")
    sandbox_mode: DaemonSandboxMode


class BrowserHealthCommand(_StrictModel):
    id: str = Field(..., pattern=rf"^{_REQUEST_ID_PATTERN}$")
    op: Literal["health"]


class BrowserShutdownCommand(_StrictModel):
    id: str = Field(..., pattern=rf"^{_REQUEST_ID_PATTERN}$")
    op: Literal["shutdown"]


class BrowserFetchCommand(_StrictModel):
    """Host → daemon fetch command; top-level URL strictly ``http(s)://`` (D2)."""

    id: str = Field(..., pattern=rf"^{_REQUEST_ID_PATTERN}$")
    op: Literal["fetch"]
    url: str
    actions: tuple[BrowserAction, ...] = Field(default=(), max_length=MAX_FETCH_ACTIONS)
    timeout_ms: int = Field(default=DEFAULT_FETCH_TIMEOUT_MS, ge=1_000, le=MAX_FETCH_TIMEOUT_MS)
    max_xhr_items: int = Field(default=DEFAULT_MAX_XHR_ITEMS, ge=0, le=MAX_XHR_ITEMS)
    max_xhr_item_bytes: int = Field(
        default=DEFAULT_MAX_XHR_ITEM_BYTES, ge=0, le=DEFAULT_MAX_XHR_TOTAL_BYTES
    )
    max_xhr_total_bytes: int = Field(
        default=DEFAULT_MAX_XHR_TOTAL_BYTES, ge=0, le=DEFAULT_MAX_XHR_TOTAL_BYTES
    )
    ignore_https_errors: bool = False

    @field_validator(
        "timeout_ms", "max_xhr_items", "max_xhr_item_bytes", "max_xhr_total_bytes", mode="before"
    )
    @classmethod
    def _no_bool_ints(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _validate_http_url(value, "BrowserFetchCommand.url")


BrowserControlCommand = Annotated[
    BrowserHealthCommand | BrowserShutdownCommand | BrowserFetchCommand,
    Field(discriminator="op"),
]
BrowserControlRequest: TypeAdapter[
    BrowserHealthCommand | BrowserShutdownCommand | BrowserFetchCommand
] = TypeAdapter(BrowserControlCommand)


class BrowserCapturedXHRPayload(_StrictModel):
    """Bounded XHR/fetch response captured by the daemon (body base64-encoded)."""

    url: str
    method: str = Field(default="GET", pattern=rf"^{_HTTP_METHOD_PATTERN}$")
    status_code: int = Field(..., ge=100, le=599)
    content_type: str = Field(..., min_length=1, max_length=_MAX_CONTENT_TYPE_CHARS)
    body_b64: str = Field(..., max_length=((DEFAULT_MAX_XHR_ITEM_BYTES + 2) // 3) * 4)

    @field_validator("status_code", mode="before")
    @classmethod
    def _no_bool_status(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _validate_http_url(value, "BrowserCapturedXHRPayload.url")

    @field_validator("body_b64")
    @classmethod
    def _validate_body(cls, value: str) -> str:
        return _validate_b64(value, "body_b64")


class BrowserFetchReply(_StrictModel):
    """Daemon → host successful fetch reply."""

    id: str = Field(..., pattern=rf"^{_REQUEST_ID_PATTERN}$")
    ok: Literal[True]
    url: str
    status_code: int = Field(..., ge=0, le=599)
    content_type: str = Field(default="", max_length=_MAX_CONTENT_TYPE_CHARS)
    html_b64: str
    captured_xhr: tuple[BrowserCapturedXHRPayload, ...] = Field(
        default=(), max_length=MAX_XHR_ITEMS
    )
    pages_served: int = Field(..., ge=0)

    @field_validator("status_code", "pages_served", mode="before")
    @classmethod
    def _no_bool_ints(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _validate_http_url(value, "BrowserFetchReply.url")

    @field_validator("html_b64")
    @classmethod
    def _validate_html(cls, value: str) -> str:
        return _validate_b64(value, "html_b64")


class BrowserHealthReply(_StrictModel):
    id: str = Field(..., pattern=rf"^{_REQUEST_ID_PATTERN}$")
    ok: Literal[True]
    pages_served: int = Field(..., ge=0)
    sandbox_mode: DaemonSandboxMode

    @field_validator("pages_served", mode="before")
    @classmethod
    def _no_bool_ints(cls, value: Any) -> Any:
        return _reject_bool(value)


class BrowserShutdownReply(_StrictModel):
    id: str = Field(..., pattern=rf"^{_REQUEST_ID_PATTERN}$")
    ok: Literal[True]


class BrowserErrorReply(_StrictModel):
    id: str = Field(..., pattern=rf"^{_REQUEST_ID_PATTERN}$")
    ok: Literal[False]
    error_code: str = Field(..., pattern=rf"^{_ERROR_CODE_PATTERN}$")
    error: str = Field(..., max_length=_MAX_ERROR_CHARS)


__all__ = [
    "BROWSER_CONTAINER_NAME_PREFIX",
    "BROWSER_CONTAINER_UID_GID",
    "BROWSER_IMAGE_ID_FILENAME",
    "BROWSER_INSTANCE_LABEL_KEY",
    "BROWSER_LABEL",
    "BROWSER_LABEL_KEY",
    "BROWSER_LABEL_VALUE",
    "CONTAINER_CONTROL_SOCK",
    "CONTAINER_EGRESS_SOCK",
    "CONTAINER_TOKEN_PATH",
    "DEFAULT_BROWSER_CPUS",
    "DEFAULT_BROWSER_MEMORY",
    "DEFAULT_BROWSER_PIDS_LIMIT",
    "DEFAULT_BROWSER_SHM_SIZE",
    "DEFAULT_BROWSER_TMPFS_SIZE",
    "DEFAULT_MAX_XHR_ITEMS",
    "DEFAULT_MAX_XHR_ITEM_BYTES",
    "DEFAULT_MAX_XHR_TOTAL_BYTES",
    "DEFAULT_RECYCLE_EVERY_PAGES",
    "FAREN_BROWSER_ALLOW_NO_SANDBOX_ENV",
    "FAREN_BROWSER_IMAGE_DIGEST_ENV",
    "FAREN_BROWSER_NO_SANDBOX_CONTAINER_ENV",
    "MAX_CONTROL_REPLY_BYTES",
    "BrowserCapturedXHRPayload",
    "BrowserControlCommand",
    "BrowserControlRequest",
    "BrowserErrorReply",
    "BrowserFetchCommand",
    "BrowserFetchReply",
    "BrowserHealthCommand",
    "BrowserHealthReply",
    "BrowserHelloMessage",
    "BrowserRunnerConfig",
    "BrowserSandboxMode",
    "BrowserShutdownCommand",
    "BrowserShutdownReply",
    "DaemonSandboxMode",
    "build_browser_container_name",
    "build_browser_docker_run_argv",
    "bundled_seccomp_profile_path",
    "compute_browser_instance_id",
    "parse_allow_no_sandbox_env",
    "validate_browser_container_name",
]
