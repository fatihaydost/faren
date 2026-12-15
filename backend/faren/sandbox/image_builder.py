"""Host-side sandbox image builder, tag resolver, and license allowlist validator.

Invokes ``git`` and ``docker`` exclusively through ``asyncio.create_subprocess_exec`` so
host code under ``backend/faren/sandbox/`` stays completely free of ``subprocess``,
``importlib``, dynamic execution, or imports of container-only ``faren.sandbox.image`` assets.
"""

from __future__ import annotations

import asyncio
import errno
import os
import re
import stat
import tempfile
from collections.abc import Coroutine, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FAREN_SANDBOX_IMAGE_ENV: str = "FAREN_SANDBOX_IMAGE"
FAREN_SANDBOX_IMAGE_DIGEST_ENV: str = "FAREN_SANDBOX_IMAGE_DIGEST"
DEFAULT_SANDBOX_IMAGE_REPO: str = "faren-sandbox"
SANDBOX_IMAGE_ID_FILENAME: str = "sandbox-image-id"
SANDBOX_IMAGE_DIR: Path = Path(__file__).resolve().parent / "image"
_MAX_IMAGE_ID_FILE_BYTES: int = 256

APPROVED_LICENSES: frozenset[str] = frozenset(
    {
        "MIT",
        "MIT-0",
        "MIT-CMU",
        "HPND",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "Apache-2.0",
        "PSF-2.0",
    }
)
_APPROVED_LOWER: frozenset[str] = frozenset(lic.lower() for lic in APPROVED_LICENSES)
_PEP503_PATTERN: str = r"[-_.]+"
_TOKEN_PATTERN: str = r"\(|\)|/|[^\s()/]+"
_GIT_SHA_PATTERN: str = r"^[0-9a-f]{7,40}$"
_IMAGE_ID_PATTERN: str = r"^sha256:[0-9a-f]{64}$"

DEFAULT_GIT_TIMEOUT_S: float = 5.0
DEFAULT_DOCKER_BUILD_TIMEOUT_S: float = 600.0
DEFAULT_DOCKER_INSPECT_TIMEOUT_S: float = 10.0


class SandboxImageBuildError(RuntimeError):
    """Raised when building or inspecting the local FarenAI sandbox image fails."""


@dataclass(frozen=True, slots=True)
class BuiltSandboxImage:
    """Result returned after building and inspecting a local sandbox Docker image."""

    tag: str
    image_id: str


def normalize_package_name(name: str) -> str:
    """Normalize a Python package distribution name according to PEP 503."""
    return re.sub(_PEP503_PATTERN, "-", name.strip()).lower()


def is_approved_license(expression: str) -> bool:
    """Return True iff every license atom in a valid SPDX-like expression is approved."""
    if not isinstance(expression, str):
        return False
    tokens = re.findall(_TOKEN_PATTERN, expression.strip())
    if not tokens:
        return False

    pos = 0

    def parse_expr() -> bool:
        nonlocal pos
        if not parse_term():
            return False
        while pos < len(tokens):
            tok = tokens[pos]
            if tok == "/" or tok.upper() in {"OR", "AND"}:
                pos += 1
                if not parse_term():
                    return False
            else:
                break
        return True

    def parse_term() -> bool:
        nonlocal pos
        if pos >= len(tokens):
            return False
        tok = tokens[pos]
        if tok == "(":
            pos += 1
            if not parse_expr():
                return False
            if pos >= len(tokens) or tokens[pos] != ")":
                return False
            pos += 1
            return True
        if tok in {")", "/"} or tok.upper() in {"OR", "AND", "WITH"}:
            return False
        pos += 1
        return tok.lower() in _APPROVED_LOWER

    return parse_expr() and pos == len(tokens)


def validate_license_allowlist(
    installed: Mapping[str, str],
    allowlist: Mapping[str, str],
) -> list[str]:
    """Validate installed package licenses against an explicit permissive allowlist.

    Returns a deterministic list of human-readable violation strings (empty means compliant).
    Unlisted packages always fail even if their reported license metadata is empty.
    """
    violations: list[str] = []
    normalized_allowlist: dict[str, str] = {}

    for raw_pkg, raw_license in allowlist.items():
        if not isinstance(raw_pkg, str) or not raw_pkg.strip():
            violations.append(f"Allowlist contains invalid package key: {raw_pkg!r}")
            continue
        norm_pkg = normalize_package_name(raw_pkg)
        if norm_pkg in normalized_allowlist:
            violations.append(f"Allowlist contains duplicate package entry for {norm_pkg!r}")
        if not isinstance(raw_license, str) or not is_approved_license(raw_license):
            violations.append(
                f"Allowlist entry for {raw_pkg!r} has non-approved license {raw_license!r}"
            )
        normalized_allowlist[norm_pkg] = raw_license if isinstance(raw_license, str) else ""

    for pkg in sorted(installed.keys(), key=lambda name: normalize_package_name(name)):
        reported = installed[pkg]
        norm_pkg = normalize_package_name(pkg)
        if norm_pkg not in normalized_allowlist:
            violations.append(
                f"Unlisted package {pkg!r} (reported license: {reported!r}) is not in allowlist"
            )
            continue

        if not isinstance(reported, str):
            violations.append(
                f"Package {pkg!r} has non-string license metadata of type {type(reported).__name__}"
            )
            continue

        reported_clean = reported.strip()
        if reported_clean and not is_approved_license(reported_clean):
            violations.append(
                f"Package {pkg!r} reports non-approved license metadata {reported_clean!r}"
            )

    return violations


def _run_coro_sync[T](coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async coroutine synchronously, even if an event loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="faren-img-build") as pool:
        return pool.submit(asyncio.run, coro).result()


async def _exec_command(
    argv: list[str],
    *,
    timeout_s: float,
) -> tuple[int, str, str]:
    """Run an external command via ``asyncio.create_subprocess_exec`` with bounded timeout."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        proc.kill()
        try:
            await asyncio.wait_for(proc.communicate(), timeout=2.0)
        except Exception:
            pass
        raise

    rc = proc.returncode if proc.returncode is not None else -1
    return (
        rc,
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace"),
    )


def resolve_default_image_tag(repo_root: Path | None = None) -> str:
    """Resolve default sandbox image tag ``faren-sandbox:<short-sha>`` or ``faren-sandbox:dev``."""
    target_dir = (
        repo_root.resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    )
    if not target_dir.is_dir():
        return f"{DEFAULT_SANDBOX_IMAGE_REPO}:dev"

    async def _query_git_sha() -> str:
        try:
            rc, stdout, _stderr = await _exec_command(
                ["git", "-C", str(target_dir), "rev-parse", "--short", "HEAD"],
                timeout_s=DEFAULT_GIT_TIMEOUT_S,
            )
        except (OSError, TimeoutError):
            return ""
        if rc != 0:
            return ""
        return stdout.strip().lower()

    short_sha = _run_coro_sync(_query_git_sha())
    if re.fullmatch(_GIT_SHA_PATTERN, short_sha):
        return f"{DEFAULT_SANDBOX_IMAGE_REPO}:{short_sha}"
    return f"{DEFAULT_SANDBOX_IMAGE_REPO}:dev"


def _validate_image_tag(tag: str) -> str:
    cleaned = tag.strip()
    if not cleaned:
        raise SandboxImageBuildError("Docker image tag must not be empty")
    if cleaned.startswith("-"):
        raise SandboxImageBuildError(f"Docker image tag must not start with '-': {cleaned!r}")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise SandboxImageBuildError(
            f"Docker image tag contains whitespace or control characters: {cleaned!r}"
        )
    return cleaned


_NON_FSYNCABLE_DIR_ERRNOS: frozenset[int] = frozenset(
    code
    for code in (
        errno.EINVAL,
        errno.EBADF,
        errno.EPERM,
        errno.EACCES,
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
    )
    if isinstance(code, int)
)


def _fsync_directory_best_effort(directory: Path) -> None:
    """Best-effort ``os.fsync`` on ``directory`` after atomic file replacement (m7)."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(directory, flags)
    except OSError as exc:
        if exc.errno in _NON_FSYNCABLE_DIR_ERRNOS:
            return
        raise
    try:
        os.fsync(dir_fd)
    except OSError as exc:
        if exc.errno in _NON_FSYNCABLE_DIR_ERRNOS:
            return
        raise
    finally:
        os.close(dir_fd)


def write_persisted_sandbox_image_id(path: Path, image_id: str) -> Path:
    """Atomically persist a validated sandbox Image ID (``sha256:<64-hex>``) to ``path``."""
    if not isinstance(path, Path):
        raise TypeError(f"path must be a Path, got {type(path).__name__}")
    cleaned = image_id.strip() if isinstance(image_id, str) else ""
    if not re.fullmatch(_IMAGE_ID_PATTERN, cleaned):
        raise ValueError(
            f"Invalid Docker Image ID {image_id!r}; expected immutable sha256:<64 lowercase hex>"
        )
    if path.is_symlink():
        raise ValueError(f"Refusing to write sandbox Image ID through symlink: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".sandbox-image-id.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, f"{cleaned}\n".encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _fsync_directory_best_effort(path.parent)
    return path


def read_persisted_sandbox_image_id(path: Path) -> str | None:
    """Read persisted sandbox Image ID from ``path`` (``None`` if absent; fail-closed if bad)."""
    if not isinstance(path, Path):
        raise TypeError(f"path must be a Path, got {type(path).__name__}")

    flags = os.O_RDONLY | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"Refusing to read symlinked sandbox Image ID file: {path}") from exc
        raise ValueError(f"Failed to read persisted sandbox Image ID from {path}: {exc}") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Refusing to read non-regular sandbox Image ID file: {path}")
        raw = os.read(fd, _MAX_IMAGE_ID_FILE_BYTES + 1)
    finally:
        os.close(fd)

    if len(raw) > _MAX_IMAGE_ID_FILE_BYTES:
        raise ValueError(f"Persisted sandbox Image ID file {path} exceeds maximum length")
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise ValueError(f"Persisted sandbox Image ID file {path} contains invalid bytes") from exc

    if not re.fullmatch(_IMAGE_ID_PATTERN, text):
        raise ValueError(
            f"Persisted sandbox Image ID in {path} is invalid ({text!r}); "
            "expected immutable sha256:<64 lowercase hex>"
        )
    return text


def build_sandbox_image(
    *,
    tag: str | None = None,
    also_tag_latest: bool = True,
    no_cache: bool = False,
    docker_bin: str | None = None,
    persist_image_id_path: Path | None = None,
    build_timeout_s: float = DEFAULT_DOCKER_BUILD_TIMEOUT_S,
    inspect_timeout_s: float = DEFAULT_DOCKER_INSPECT_TIMEOUT_S,
) -> BuiltSandboxImage:
    """Build the locked-inputs FarenAI sandbox image and return its tag and verified Image ID."""
    dockerfile_path = SANDBOX_IMAGE_DIR / "Dockerfile"
    if not dockerfile_path.is_file():
        raise SandboxImageBuildError(f"Missing sandbox Dockerfile at {dockerfile_path}")

    resolved_tag = _validate_image_tag(tag if tag is not None else resolve_default_image_tag())
    tags = [resolved_tag]
    if also_tag_latest:
        latest_tag = f"{DEFAULT_SANDBOX_IMAGE_REPO}:latest"
        if latest_tag not in tags:
            tags.append(latest_tag)

    resolved_docker_bin = (
        docker_bin if docker_bin is not None else os.environ.get("FAREN_DOCKER_BIN", "docker")
    )

    build_argv: list[str] = [resolved_docker_bin, "build", "-f", str(dockerfile_path)]
    for candidate_tag in tags:
        build_argv.extend(["-t", candidate_tag])
    if no_cache:
        build_argv.append("--no-cache")
    build_argv.append(str(SANDBOX_IMAGE_DIR))

    inspect_argv: list[str] = [
        resolved_docker_bin,
        "image",
        "inspect",
        "--format",
        "{{.Id}}",
        resolved_tag,
    ]

    async def _build_and_inspect() -> BuiltSandboxImage:
        try:
            rc, stdout, stderr = await _exec_command(build_argv, timeout_s=build_timeout_s)
        except FileNotFoundError as exc:
            raise SandboxImageBuildError(
                f"Docker CLI binary {resolved_docker_bin!r} not found in PATH"
            ) from exc
        except TimeoutError as exc:
            raise SandboxImageBuildError(
                f"docker build timed out after {build_timeout_s:.1f}s for tag {resolved_tag!r}"
            ) from exc
        except OSError as exc:
            raise SandboxImageBuildError(f"Failed to invoke docker build: {exc}") from exc

        if rc != 0:
            detail = (stderr.strip() or stdout.strip() or f"exit code {rc}")[-4096:]
            raise SandboxImageBuildError(
                f"docker build failed (exit {rc}) for {resolved_tag!r}:\n{detail}"
            )

        try:
            inspect_rc, inspect_out, inspect_err = await _exec_command(
                inspect_argv,
                timeout_s=inspect_timeout_s,
            )
        except TimeoutError as exc:
            raise SandboxImageBuildError(
                f"docker image inspect timed out after {inspect_timeout_s:.1f}s "
                f"for {resolved_tag!r}"
            ) from exc
        except OSError as exc:
            raise SandboxImageBuildError(
                f"Failed to invoke docker image inspect for {resolved_tag!r}: {exc}"
            ) from exc

        if inspect_rc != 0:
            detail = inspect_err.strip() or inspect_out.strip() or f"exit code {inspect_rc}"
            raise SandboxImageBuildError(
                f"docker image inspect failed (exit {inspect_rc}) for {resolved_tag!r}: {detail}"
            )

        image_id = inspect_out.strip()
        if not re.fullmatch(_IMAGE_ID_PATTERN, image_id):
            raise SandboxImageBuildError(
                f"docker image inspect returned unexpected Image ID {image_id!r} "
                f"(expected sha256:<64-hex>)"
            )

        return BuiltSandboxImage(tag=resolved_tag, image_id=image_id)

    built = _run_coro_sync(_build_and_inspect())
    if persist_image_id_path is not None:
        try:
            write_persisted_sandbox_image_id(persist_image_id_path, built.image_id)
        except (OSError, ValueError) as exc:
            raise SandboxImageBuildError(
                f"Built image {built.tag!r} ({built.image_id}) but failed to persist Image ID to "
                f"{persist_image_id_path}: {exc}"
            ) from exc
    return built


__all__ = [
    "APPROVED_LICENSES",
    "DEFAULT_DOCKER_BUILD_TIMEOUT_S",
    "DEFAULT_DOCKER_INSPECT_TIMEOUT_S",
    "DEFAULT_GIT_TIMEOUT_S",
    "DEFAULT_SANDBOX_IMAGE_REPO",
    "FAREN_SANDBOX_IMAGE_DIGEST_ENV",
    "FAREN_SANDBOX_IMAGE_ENV",
    "SANDBOX_IMAGE_DIR",
    "SANDBOX_IMAGE_ID_FILENAME",
    "BuiltSandboxImage",
    "SandboxImageBuildError",
    "build_sandbox_image",
    "is_approved_license",
    "normalize_package_name",
    "read_persisted_sandbox_image_id",
    "resolve_default_image_tag",
    "validate_license_allowlist",
    "write_persisted_sandbox_image_id",
]
