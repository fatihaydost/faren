"""Host-side builder and Image ID resolver for the locked-inputs ``faren-browser`` image.

Mirrors ``faren.sandbox.image_builder``: ``git``/``docker`` run only through
``asyncio.create_subprocess_exec`` and the immutable ``sha256:`` Image ID is persisted
atomically to ``<data_dir>/browser_image_id``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from faren.browser.config import BROWSER_IMAGE_ID_FILENAME, FAREN_BROWSER_IMAGE_DIGEST_ENV
from faren.sandbox.docker_config import validate_image_id
from faren.sandbox.image_builder import (
    DEFAULT_DOCKER_BUILD_TIMEOUT_S,
    DEFAULT_DOCKER_INSPECT_TIMEOUT_S,
    _exec_command,
    _run_coro_sync,
    read_persisted_sandbox_image_id,
    resolve_default_image_tag,
    write_persisted_sandbox_image_id,
)

DEFAULT_BROWSER_IMAGE_REPO: str = "faren-browser"
BROWSER_IMAGE_DIR: Path = Path(__file__).resolve().parent / "image"
# The build context is the ``faren`` package root so ``sandbox/image/license_audit.py`` is
# reused verbatim by the browser Dockerfile instead of being duplicated.
BROWSER_BUILD_CONTEXT_DIR: Path = BROWSER_IMAGE_DIR.parents[1]
# Chromium + system deps download is much larger than the sandbox image.
DEFAULT_BROWSER_BUILD_TIMEOUT_S: float = max(DEFAULT_DOCKER_BUILD_TIMEOUT_S, 1800.0)
_IMAGE_ID_PATTERN: str = r"^sha256:[0-9a-f]{64}$"


class BrowserImageBuildError(RuntimeError):
    """Raised when building or inspecting the local ``faren-browser`` image fails."""


@dataclass(frozen=True, slots=True)
class BuiltBrowserImage:
    """Tag and verified immutable Image ID of a freshly built ``faren-browser`` image."""

    tag: str
    image_id: str


def resolve_default_browser_image_tag(repo_root: Path | None = None) -> str:
    """Resolve ``faren-browser:<short-sha>`` (or ``faren-browser:dev`` outside git)."""
    sandbox_tag = resolve_default_image_tag(repo_root)
    return f"{DEFAULT_BROWSER_IMAGE_REPO}:{sandbox_tag.split(':', 1)[1]}"


def _validate_image_tag(tag: str) -> str:
    cleaned = tag.strip()
    if not cleaned:
        raise BrowserImageBuildError("Docker image tag must not be empty")
    if cleaned.startswith("-"):
        raise BrowserImageBuildError(f"Docker image tag must not start with '-': {cleaned!r}")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise BrowserImageBuildError(
            f"Docker image tag contains whitespace or control characters: {cleaned!r}"
        )
    return cleaned


def resolve_browser_image_id(
    *,
    data_dir: Path | None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the verified browser Image ID: env digest first, then persisted pin file.

    Returns ``None`` when neither source is configured; raises ``ValueError`` (fail closed)
    when a configured value is not an immutable ``sha256:<64 lowercase hex>`` Image ID.
    """
    source = os.environ if env is None else env
    raw_env = source.get(FAREN_BROWSER_IMAGE_DIGEST_ENV)
    if raw_env is not None and raw_env.strip():
        return validate_image_id(raw_env.strip())
    if data_dir is None:
        return None
    return read_persisted_sandbox_image_id(data_dir / BROWSER_IMAGE_ID_FILENAME)


def build_browser_image(
    *,
    tag: str | None = None,
    also_tag_latest: bool = True,
    no_cache: bool = False,
    docker_bin: str | None = None,
    persist_image_id_path: Path | None = None,
    build_timeout_s: float = DEFAULT_BROWSER_BUILD_TIMEOUT_S,
    inspect_timeout_s: float = DEFAULT_DOCKER_INSPECT_TIMEOUT_S,
) -> BuiltBrowserImage:
    """Build the ``faren-browser`` image and return its tag and verified Image ID."""
    dockerfile_path = BROWSER_IMAGE_DIR / "Dockerfile"
    resolved_tag = _validate_image_tag(
        tag if tag is not None else resolve_default_browser_image_tag()
    )
    if not dockerfile_path.is_file():
        raise BrowserImageBuildError(f"Missing browser Dockerfile at {dockerfile_path}")

    tags = [resolved_tag]
    latest_tag = f"{DEFAULT_BROWSER_IMAGE_REPO}:latest"
    if also_tag_latest and latest_tag not in tags:
        tags.append(latest_tag)

    resolved_docker_bin = (
        docker_bin if docker_bin is not None else os.environ.get("FAREN_DOCKER_BIN", "docker")
    )
    build_argv: list[str] = [resolved_docker_bin, "build", "-f", str(dockerfile_path)]
    for candidate in tags:
        build_argv.extend(["-t", candidate])
    if no_cache:
        build_argv.append("--no-cache")
    build_argv.append(str(BROWSER_BUILD_CONTEXT_DIR))
    inspect_argv = [resolved_docker_bin, "image", "inspect", "--format", "{{.Id}}", resolved_tag]

    async def _build_and_inspect() -> BuiltBrowserImage:
        try:
            rc, stdout, stderr = await _exec_command(build_argv, timeout_s=build_timeout_s)
        except FileNotFoundError as exc:
            raise BrowserImageBuildError(
                f"Docker CLI binary {resolved_docker_bin!r} not found in PATH"
            ) from exc
        except TimeoutError as exc:
            raise BrowserImageBuildError(
                f"docker build timed out after {build_timeout_s:.1f}s for tag {resolved_tag!r}"
            ) from exc
        except OSError as exc:
            raise BrowserImageBuildError(f"Failed to invoke docker build: {exc}") from exc
        if rc != 0:
            detail = (stderr.strip() or stdout.strip() or f"exit code {rc}")[-4096:]
            raise BrowserImageBuildError(
                f"docker build failed (exit {rc}) for {resolved_tag!r}:\n{detail}"
            )

        try:
            inspect_rc, inspect_out, inspect_err = await _exec_command(
                inspect_argv, timeout_s=inspect_timeout_s
            )
        except TimeoutError as exc:
            raise BrowserImageBuildError(
                f"docker image inspect timed out after {inspect_timeout_s:.1f}s "
                f"for {resolved_tag!r}"
            ) from exc
        except OSError as exc:
            raise BrowserImageBuildError(
                f"Failed to invoke docker image inspect for {resolved_tag!r}: {exc}"
            ) from exc
        if inspect_rc != 0:
            detail = inspect_err.strip() or inspect_out.strip() or f"exit code {inspect_rc}"
            raise BrowserImageBuildError(
                f"docker image inspect failed (exit {inspect_rc}) for {resolved_tag!r}: {detail}"
            )
        image_id = inspect_out.strip()
        if not re.fullmatch(_IMAGE_ID_PATTERN, image_id):
            raise BrowserImageBuildError(
                f"docker image inspect returned unexpected Image ID {image_id!r} "
                "(expected sha256:<64-hex>)"
            )
        return BuiltBrowserImage(tag=resolved_tag, image_id=image_id)

    built = _run_coro_sync(_build_and_inspect())
    if persist_image_id_path is not None:
        try:
            write_persisted_sandbox_image_id(persist_image_id_path, built.image_id)
        except (OSError, ValueError) as exc:
            raise BrowserImageBuildError(
                f"Built image {built.tag!r} ({built.image_id}) but failed to persist Image ID to "
                f"{persist_image_id_path}: {exc}"
            ) from exc
    return built


__all__ = [
    "BROWSER_BUILD_CONTEXT_DIR",
    "BROWSER_IMAGE_DIR",
    "DEFAULT_BROWSER_BUILD_TIMEOUT_S",
    "DEFAULT_BROWSER_IMAGE_REPO",
    "BrowserImageBuildError",
    "BuiltBrowserImage",
    "build_browser_image",
    "resolve_browser_image_id",
    "resolve_default_browser_image_tag",
]
