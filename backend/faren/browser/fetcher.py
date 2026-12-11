"""Managed ``faren-browser`` container lifecycle and Tier-3 BrowserFetcher (ADR-001 Amendment 2).

Implements C3 (reversed control channel over single-file Unix socket mounts with per-boot bearer
token and 16 MiB Pydantic-validated reply cap), C4/D1 (minimal seccomp vs explicit opt-in
``no_sandbox_fallback``), C6 (mandatory per-fetch proxy budgets + container restart on socket
recreation), n5 (single authenticated control connection per boot + TTL-cached health status),
global ``asyncio.Semaphore(1)`` serialization, periodic auto-recycle, crash recovery, and
instance-scoped orphan reaping.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import shutil
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag

from pydantic import ValidationError

from faren.browser.config import (
    BROWSER_CONTAINER_NAME_PREFIX,
    BROWSER_INSTANCE_LABEL_KEY,
    BROWSER_LABEL,
    DEFAULT_FETCH_TIMEOUT_MS,
    MAX_CONTROL_REPLY_BYTES,
    BrowserErrorReply,
    BrowserFetchCommand,
    BrowserFetchReply,
    BrowserHealthCommand,
    BrowserHealthReply,
    BrowserHelloMessage,
    BrowserRunnerConfig,
    BrowserSandboxMode,
    BrowserShutdownCommand,
    build_browser_container_name,
    build_browser_docker_run_argv,
)
from faren.browser.egress_proxy import (
    DEFAULT_MAX_REQUESTS_PER_FETCH,
    DEFAULT_MAX_TOTAL_BYTES_PER_FETCH,
    HostSSRFEgressProxy,
    ProxyStats,
)
from faren.browser.image_builder import resolve_browser_image_id
from faren.fetch.http_fetcher import (
    FetchedDocument,
    FetchedXHR,
    FetchError,
    FetchErrorCode,
    _extract_next_link,
)
from faren.fetch.snapshot_store import (
    MAX_CAPTURED_XHR_ITEM_BYTES,
    MAX_CAPTURED_XHR_PER_DOC,
    MAX_CAPTURED_XHR_TOTAL_BYTES,
)
from faren.fetch.ssrf import DNSResolver, FetchPolicy, SystemDNSResolver
from faren.ids import new_ulid
from faren.sandbox.docker_config import validate_image_id
from faren.sources.models import (
    BrowserAction,
    FetchPlan,
    NextLinkPagination,
    UrlTemplatePagination,
)

logger = logging.getLogger(__name__)

DEFAULT_DOCKER_HELPER_TIMEOUT_S: float = 10.0
DEFAULT_BOOT_TIMEOUT_S: float = 25.0
DEFAULT_HEALTH_CACHE_TTL_S: float = 30.0
DEFAULT_SHUTDOWN_GRACE_S: float = 2.0
_HELLO_MAX_BYTES: int = 4_096
_MAX_UNIX_SOCKET_PATH_BYTES: int = 100
_DEFAULT_CONTENT_TYPE: str = "text/html; charset=utf-8"

DockerExecCallable = Callable[[Sequence[str], float], Awaitable[tuple[int, str, str]]]


class _ControlFrameTooLargeError(Exception):
    """Raised when a control channel line exceeds ``MAX_CONTROL_REPLY_BYTES``."""


class _ControlDisconnectError(Exception):
    """Raised when the daemon control connection drops mid-command (crash/OOM)."""


@dataclass(frozen=True, slots=True)
class BrowserHealthInfo:
    """Cached runtime availability and active sandbox mode for ``GET /api/health`` (D1, D5)."""

    available: bool
    sandbox_mode: BrowserSandboxMode
    image_id: str | None = None
    reason: str = ""


@dataclass(slots=True)
class _ActiveBoot:
    boot_id: str
    container_name: str
    image_id: str
    boot_dir: Path
    egress_sock: Path
    control_sock: Path
    token_path: Path
    token: str
    proxy: HostSSRFEgressProxy
    control_server: asyncio.Server
    egress_inode: tuple[int, int]
    control_inode: tuple[int, int]
    ready_event: asyncio.Event
    accepted_once: bool = False
    control_reader: asyncio.StreamReader | None = None
    control_writer: asyncio.StreamWriter | None = None
    auth_error: str | None = None
    pages_served: int = 0


async def _default_docker_exec(argv: Sequence[str], timeout_s: float) -> tuple[int, str, str]:
    """Run a docker CLI subprocess with bounded timeout and guaranteed cleanup."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.communicate()
        raise
    return (
        proc.returncode if proc.returncode is not None else -1,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


def _write_token_file(token_path: Path, token: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(token_path, flags, 0o444)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(token.encode("ascii"))
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise
    os.chmod(token_path, 0o444)


def _prepare_boot_dir(
    *,
    run_base_dir: Path,
    container_name: str,
    instance_id: str,
    boot_id: str,
    token: str,
) -> tuple[Path, Path, Path, Path]:
    """Create a fresh ``0700`` boot dir and ``0444`` bearer token file (off event loop)."""
    run_base = run_base_dir.expanduser().resolve()
    run_base.mkdir(parents=True, exist_ok=True)
    os.chmod(run_base, 0o700)

    candidate_boot_dir = run_base / container_name
    if len(str(candidate_boot_dir / "control.sock").encode("utf-8")) <= _MAX_UNIX_SOCKET_PATH_BYTES:
        boot_dir = candidate_boot_dir
    else:
        # Linux AF_UNIX sun_path is capped at 108 bytes; fall back to a short 0700
        # instance-scoped temp directory when run_base_dir is deeply nested.
        tmp_root = Path(tempfile.gettempdir()).resolve()
        boot_dir = tmp_root / f"fbr-{instance_id[:8]}-{boot_id}"

    boot_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    os.chmod(boot_dir, 0o700)
    egress_sock = boot_dir / "egress.sock"
    control_sock = boot_dir / "control.sock"
    token_path = boot_dir / "token"
    _write_token_file(token_path, token)
    return boot_dir, egress_sock, control_sock, token_path


def _sweep_stale_boot_dirs(
    *,
    run_base_dir: Path,
    instance_id: str,
    active_boot_dir: Path | None,
) -> None:
    """Remove stale browser boot directories for this instance (off event loop)."""
    resolved_active = active_boot_dir.resolve() if active_boot_dir is not None else None
    run_base = run_base_dir.expanduser()
    if run_base.is_dir() and not run_base.is_symlink():
        for entry in run_base.iterdir():
            if not entry.name.startswith(BROWSER_CONTAINER_NAME_PREFIX):
                continue
            if entry.is_symlink() or not entry.is_dir():
                continue
            if resolved_active is not None and entry.resolve() == resolved_active:
                continue
            shutil.rmtree(entry, ignore_errors=True)

    tmp_root = Path(tempfile.gettempdir()).resolve()
    tmp_prefix = f"fbr-{instance_id[:8]}-"
    if tmp_root.is_dir():
        for entry in tmp_root.iterdir():
            if not entry.name.startswith(tmp_prefix):
                continue
            if entry.is_symlink() or not entry.is_dir():
                continue
            if resolved_active is not None and entry.resolve() == resolved_active:
                continue
            shutil.rmtree(entry, ignore_errors=True)


def _socket_inode(path: Path) -> tuple[int, int] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISSOCK(st.st_mode):
        return None
    return (st.st_dev, st.st_ino)


async def _readline_bounded(
    reader: asyncio.StreamReader,
    *,
    max_bytes: int,
    timeout_s: float,
) -> bytes:
    """Read a single newline-delimited control frame strictly capped at ``max_bytes``."""
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=timeout_s)
    except ValueError as exc:
        raise _ControlFrameTooLargeError(
            f"Control reply exceeded {max_bytes} byte frame cap"
        ) from exc
    if not line:
        raise _ControlDisconnectError("Browser daemon disconnected before sending reply")
    if len(line) > max_bytes:
        raise _ControlFrameTooLargeError(
            f"Control reply ({len(line)} bytes) exceeded {max_bytes} byte frame cap"
        )
    return line


def _map_daemon_error_code(error_code: str) -> FetchErrorCode:
    if error_code == "timeout":
        return "timeout"
    if error_code == "response_too_large":
        return "response_too_large"
    if error_code in {"ssrf_blocked", "invalid_url"}:
        return "ssrf_blocked"
    return "network_error"


class BrowserFetcher:
    """Isolated Tier-3 ``FetchPlan`` executor backed by ``faren-browser`` + Host SSRF Proxy."""

    def __init__(
        self,
        *,
        config: BrowserRunnerConfig,
        policy: FetchPolicy,
        resolver: DNSResolver | None = None,
        data_dir: Path | None = None,
        docker_exec: DockerExecCallable | None = None,
        clock: Callable[[], float] | None = None,
        boot_timeout_s: float = DEFAULT_BOOT_TIMEOUT_S,
        docker_helper_timeout_s: float = DEFAULT_DOCKER_HELPER_TIMEOUT_S,
        health_cache_ttl_s: float = DEFAULT_HEALTH_CACHE_TTL_S,
        max_requests_per_fetch: int = DEFAULT_MAX_REQUESTS_PER_FETCH,
        max_total_bytes_per_fetch: int = DEFAULT_MAX_TOTAL_BYTES_PER_FETCH,
        ignore_https_errors: bool = False,
    ) -> None:
        self._config = config
        self._policy = policy
        self._resolver: DNSResolver = resolver if resolver is not None else SystemDNSResolver()
        self._data_dir = data_dir
        self._docker_exec: DockerExecCallable = (
            docker_exec if docker_exec is not None else _default_docker_exec
        )
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._boot_timeout_s = float(boot_timeout_s)
        self._docker_helper_timeout_s = float(docker_helper_timeout_s)
        self._health_cache_ttl_s = float(health_cache_ttl_s)
        self._max_requests_per_fetch = int(max_requests_per_fetch)
        self._max_total_bytes_per_fetch = int(max_total_bytes_per_fetch)
        self._ignore_https_errors = bool(ignore_https_errors)

        self._fetch_semaphore = asyncio.Semaphore(1)
        self._lifecycle_lock = asyncio.Lock()
        self._health_lock = asyncio.Lock()
        self._boot: _ActiveBoot | None = None
        self._closed = False
        self._cached_health: BrowserHealthInfo = BrowserHealthInfo(
            available=False,
            sandbox_mode="unavailable",
            reason="not_checked",
        )
        self._cached_health_at: float | None = None

        if self._config.allow_no_sandbox:
            logger.warning(
                "BrowserFetcher configured in no_sandbox_fallback mode "
                "(FAREN_BROWSER_ALLOW_NO_SANDBOX=1); Chromium internal sandbox is disabled "
                "and Docker default seccomp applies (ADR-001 Amendment 2, C4/D1)."
            )

    @property
    def config(self) -> BrowserRunnerConfig:
        """Immutable runner configuration."""
        return self._config

    @property
    def active_container_name(self) -> str | None:
        """Current running ``faren-browser`` container name, or ``None`` if idle."""
        return self._boot.container_name if self._boot is not None else None

    @property
    def proxy_stats(self) -> ProxyStats | None:
        """Current ``HostSSRFEgressProxy`` lifetime counters for the active boot."""
        return self._boot.proxy.stats if self._boot is not None else None

    def get_health_status(self) -> BrowserHealthInfo:
        """Return the last cached browser health status synchronously (0 Docker calls, D5)."""
        if self._boot is not None:
            return BrowserHealthInfo(
                available=True,
                sandbox_mode=self._config.sandbox_mode,
                image_id=self._boot.image_id,
            )
        return self._cached_health

    def _set_cached_health(self, info: BrowserHealthInfo) -> BrowserHealthInfo:
        self._cached_health = info
        self._cached_health_at = self._clock()
        return info

    def _resolve_configured_image_id(self) -> str | None:
        if self._config.expected_image_id is not None:
            return self._config.expected_image_id
        try:
            return resolve_browser_image_id(data_dir=self._data_dir)
        except ValueError as exc:
            logger.warning("Invalid configured faren-browser image ID: %s", exc)
            return None

    async def _inspect_image_id(self, candidate_id: str) -> str | None:
        try:
            rc, stdout, _stderr = await self._docker_exec(
                [
                    self._config.docker_bin,
                    "image",
                    "inspect",
                    "--format",
                    "{{.Id}}",
                    candidate_id,
                ],
                self._docker_helper_timeout_s,
            )
        except (FileNotFoundError, TimeoutError, OSError):
            return None
        if rc != 0:
            return None
        resolved = stdout.strip()
        try:
            validated = validate_image_id(resolved)
        except ValueError:
            return None
        if validated != candidate_id:
            return None
        return validated

    async def check_health_status(self, *, force: bool = False) -> BrowserHealthInfo:
        """Return TTL-cached browser availability & sandbox mode (D1, D5, n5)."""
        if not force and self._boot is not None:
            return self._set_cached_health(
                BrowserHealthInfo(
                    available=True,
                    sandbox_mode=self._config.sandbox_mode,
                    image_id=self._boot.image_id,
                )
            )
        if (
            not force
            and self._cached_health_at is not None
            and (self._clock() - self._cached_health_at) < self._health_cache_ttl_s
        ):
            return self._cached_health

        async with self._health_lock:
            if (
                not force
                and self._cached_health_at is not None
                and (self._clock() - self._cached_health_at) < self._health_cache_ttl_s
            ):
                return self._cached_health

            if self._closed:
                return self._set_cached_health(
                    BrowserHealthInfo(
                        available=False,
                        sandbox_mode="unavailable",
                        reason="closed",
                    )
                )

            candidate_id = self._resolve_configured_image_id()
            if candidate_id is None:
                return self._set_cached_health(
                    BrowserHealthInfo(
                        available=False,
                        sandbox_mode="unavailable",
                        reason="browser_image_not_configured",
                    )
                )

            verified_id = await self._inspect_image_id(candidate_id)
            if verified_id is None:
                return self._set_cached_health(
                    BrowserHealthInfo(
                        available=False,
                        sandbox_mode="unavailable",
                        reason="browser_image_or_docker_unavailable",
                    )
                )

            return self._set_cached_health(
                BrowserHealthInfo(
                    available=True,
                    sandbox_mode=self._config.sandbox_mode,
                    image_id=verified_id,
                )
            )

    def _boot_is_healthy(self, boot: _ActiveBoot) -> bool:
        if boot.control_reader is None or boot.control_writer is None:
            return False
        if boot.control_writer.is_closing():
            return False
        if boot.control_reader.at_eof():
            return False
        if _socket_inode(boot.egress_sock) != boot.egress_inode:
            return False
        if _socket_inode(boot.control_sock) != boot.control_inode:
            return False
        return True

    async def _rm_container(self, container_name: str) -> None:
        with contextlib.suppress(FileNotFoundError, TimeoutError, OSError):
            await self._docker_exec(
                [self._config.docker_bin, "rm", "-f", container_name],
                self._docker_helper_timeout_s,
            )

    async def _teardown_boot(self, boot: _ActiveBoot, *, graceful: bool = False) -> None:
        if self._boot is boot:
            self._boot = None

        if graceful and boot.control_writer is not None and not boot.control_writer.is_closing():
            try:
                cmd = BrowserShutdownCommand(id=f"sd_{new_ulid()}", op="shutdown")
                boot.control_writer.write((cmd.model_dump_json() + "\n").encode("ascii"))
                await asyncio.wait_for(
                    boot.control_writer.drain(), timeout=DEFAULT_SHUTDOWN_GRACE_S
                )
                if boot.control_reader is not None:
                    with contextlib.suppress(Exception):
                        await _readline_bounded(
                            boot.control_reader,
                            max_bytes=4_096,
                            timeout_s=DEFAULT_SHUTDOWN_GRACE_S,
                        )
            except Exception:
                pass

        if boot.control_writer is not None:
            boot.control_writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(boot.control_writer.wait_closed(), timeout=1.0)

        await self._rm_container(boot.container_name)

        boot.control_server.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(boot.control_server.wait_closed(), timeout=2.0)

        with contextlib.suppress(Exception):
            await boot.proxy.aclose()

        with contextlib.suppress(OSError):
            if boot.boot_dir.exists() and not boot.boot_dir.is_symlink():
                shutil.rmtree(boot.boot_dir, ignore_errors=True)

    async def _start_boot_unlocked(self, trigger_url: str) -> _ActiveBoot:
        if self._closed:
            raise FetchError(
                code="browser_unavailable",
                url=trigger_url,
                message="BrowserFetcher is closed",
            )

        candidate_id = self._resolve_configured_image_id()
        if candidate_id is None:
            self._set_cached_health(
                BrowserHealthInfo(
                    available=False,
                    sandbox_mode="unavailable",
                    reason="browser_image_not_configured",
                )
            )
            raise FetchError(
                code="browser_unavailable",
                url=trigger_url,
                message=(
                    "faren-browser image is not built or configured "
                    "(run `uv run faren browser build`)"
                ),
            )

        verified_id = await self._inspect_image_id(candidate_id)
        if verified_id is None:
            self._set_cached_health(
                BrowserHealthInfo(
                    available=False,
                    sandbox_mode="unavailable",
                    reason="browser_image_or_docker_unavailable",
                )
            )
            raise FetchError(
                code="browser_unavailable",
                url=trigger_url,
                message=(
                    f"Docker daemon or faren-browser image {candidate_id[:19]}... is unavailable"
                ),
            )

        boot_id = secrets.token_hex(6)
        container_name = build_browser_container_name(boot_id)
        token = secrets.token_urlsafe(32)
        boot_dir, egress_sock, control_sock, token_path = await asyncio.to_thread(
            _prepare_boot_dir,
            run_base_dir=self._config.run_base_dir,
            container_name=container_name,
            instance_id=self._config.instance_id,
            boot_id=boot_id,
            token=token,
        )

        proxy = HostSSRFEgressProxy(
            egress_sock,
            policy=self._policy,
            resolver=self._resolver,
        )
        control_server: asyncio.Server | None = None
        boot: _ActiveBoot | None = None
        container_started = False

        try:
            await proxy.start()
            egress_inode = _socket_inode(egress_sock)
            if egress_inode is None:
                raise RuntimeError("egress.sock missing after HostSSRFEgressProxy.start()")

            ready_event = asyncio.Event()

            async def _on_control_connect(
                reader: asyncio.StreamReader,
                writer: asyncio.StreamWriter,
            ) -> None:
                if boot is None:
                    writer.close()
                    return
                # n5: Accept at most ONE connection per container boot.
                if boot.accepted_once:
                    writer.close()
                    return
                boot.accepted_once = True
                try:
                    raw_hello = await _readline_bounded(
                        reader,
                        max_bytes=_HELLO_MAX_BYTES,
                        timeout_s=min(10.0, self._boot_timeout_s),
                    )
                    hello = BrowserHelloMessage.model_validate(json.loads(raw_hello))
                except Exception as exc:
                    boot.auth_error = f"Invalid browser daemon hello handshake: {exc}"
                    writer.close()
                    boot.ready_event.set()
                    return

                if not hmac.compare_digest(hello.token, boot.token):
                    boot.auth_error = "Browser daemon hello bearer token mismatch"
                    writer.close()
                    boot.ready_event.set()
                    return

                if hello.sandbox_mode != self._config.sandbox_mode:
                    boot.auth_error = (
                        f"Browser daemon sandbox_mode {hello.sandbox_mode!r} does not match "
                        f"configured mode {self._config.sandbox_mode!r}"
                    )
                    writer.close()
                    boot.ready_event.set()
                    return

                boot.control_reader = reader
                boot.control_writer = writer
                boot.ready_event.set()

            control_server = await asyncio.start_unix_server(
                _on_control_connect,
                path=str(control_sock),
                limit=MAX_CONTROL_REPLY_BYTES + 1,
            )
            os.chmod(control_sock, 0o666)
            control_inode = _socket_inode(control_sock)
            if control_inode is None:
                raise RuntimeError("control.sock missing after start_unix_server()")

            boot = _ActiveBoot(
                boot_id=boot_id,
                container_name=container_name,
                image_id=verified_id,
                boot_dir=boot_dir,
                egress_sock=egress_sock,
                control_sock=control_sock,
                token_path=token_path,
                token=token,
                proxy=proxy,
                control_server=control_server,
                egress_inode=egress_inode,
                control_inode=control_inode,
                ready_event=ready_event,
            )

            docker_argv = build_browser_docker_run_argv(
                container_name=container_name,
                verified_image_id=verified_id,
                browser_run_dir=boot_dir,
                config=self._config,
            )
            try:
                rc, _stdout, stderr = await self._docker_exec(
                    docker_argv,
                    self._docker_helper_timeout_s,
                )
            except (FileNotFoundError, TimeoutError, OSError) as exc:
                self._set_cached_health(
                    BrowserHealthInfo(
                        available=False,
                        sandbox_mode="unavailable",
                        reason=f"docker_run_error: {type(exc).__name__}",
                    )
                )
                raise FetchError(
                    code="browser_unavailable",
                    url=trigger_url,
                    message=f"Failed to start faren-browser container: {exc}",
                ) from exc

            if rc != 0:
                self._set_cached_health(
                    BrowserHealthInfo(
                        available=False,
                        sandbox_mode="unavailable",
                        reason="docker_run_failed",
                    )
                )
                detail = stderr.strip()[:400] or f"exit code {rc}"
                raise FetchError(
                    code="browser_unavailable",
                    url=trigger_url,
                    message=f"docker run failed for faren-browser: {detail}",
                )
            container_started = True

            try:
                await asyncio.wait_for(boot.ready_event.wait(), timeout=self._boot_timeout_s)
            except TimeoutError as exc:
                raise FetchError(
                    code="browser_unavailable",
                    url=trigger_url,
                    message=(
                        f"faren-browser daemon did not connect to control.sock within "
                        f"{self._boot_timeout_s:.1f}s"
                    ),
                ) from exc

            if boot.auth_error is not None or boot.control_reader is None:
                raise FetchError(
                    code="browser_unavailable",
                    url=trigger_url,
                    message=boot.auth_error or "faren-browser control handshake failed",
                )

            self._boot = boot
            self._set_cached_health(
                BrowserHealthInfo(
                    available=True,
                    sandbox_mode=self._config.sandbox_mode,
                    image_id=verified_id,
                )
            )
            return boot
        except BaseException:
            if boot is not None:
                await self._teardown_boot(boot, graceful=False)
            else:
                if container_started:
                    await self._rm_container(container_name)
                if control_server is not None:
                    control_server.close()
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(control_server.wait_closed(), timeout=2.0)
                with contextlib.suppress(Exception):
                    await proxy.aclose()
                with contextlib.suppress(OSError):
                    shutil.rmtree(boot_dir, ignore_errors=True)
            raise

    async def _ensure_boot(self, trigger_url: str) -> _ActiveBoot:
        async with self._lifecycle_lock:
            if self._boot is not None:
                if self._boot_is_healthy(self._boot):
                    return self._boot
                # C6 socket-inode invariant / dead stream -> restart container cleanly.
                await self._teardown_boot(self._boot, graceful=False)
            return await self._start_boot_unlocked(trigger_url)

    async def ping_daemon(self) -> BrowserHealthReply | None:
        """Send a ``health`` command over the active control socket (returns None if idle)."""
        async with self._fetch_semaphore:
            boot = self._boot
            if boot is None or not self._boot_is_healthy(boot):
                return None
            if boot.control_reader is None or boot.control_writer is None:
                raise RuntimeError("Browser daemon control stream is not connected")
            cmd = BrowserHealthCommand(id=f"hlth_{new_ulid()}", op="health")
            boot.control_writer.write((cmd.model_dump_json() + "\n").encode("ascii"))
            await asyncio.wait_for(boot.control_writer.drain(), timeout=5.0)
            raw = await _readline_bounded(
                boot.control_reader,
                max_bytes=16_384,
                timeout_s=5.0,
            )
            reply = BrowserHealthReply.model_validate(json.loads(raw))
            if reply.id != cmd.id:
                raise RuntimeError("Mismatched health reply id")
            return reply

    async def _fetch_single_url_locked(
        self,
        url: str,
        *,
        actions: Sequence[BrowserAction],
        timeout_ms: int,
    ) -> FetchedDocument:
        last_disconnect: Exception | None = None
        for attempt in range(2):
            boot = await self._ensure_boot(url)
            if boot.control_reader is None or boot.control_writer is None:
                raise RuntimeError("Browser daemon control stream is not connected")

            # C6: Mandatory fresh per-fetch proxy budget for every page fetch.
            boot.proxy.begin_fetch_budget(
                max_requests=self._max_requests_per_fetch,
                max_total_bytes=self._max_total_bytes_per_fetch,
            )

            req_id = f"fch_{new_ulid()}"
            cmd = BrowserFetchCommand(
                id=req_id,
                op="fetch",
                url=url,
                actions=tuple(actions),
                timeout_ms=timeout_ms,
                max_xhr_items=MAX_CAPTURED_XHR_PER_DOC,
                max_xhr_item_bytes=MAX_CAPTURED_XHR_ITEM_BYTES,
                max_xhr_total_bytes=MAX_CAPTURED_XHR_TOTAL_BYTES,
                ignore_https_errors=self._ignore_https_errors,
            )

            try:
                boot.control_writer.write((cmd.model_dump_json() + "\n").encode("ascii"))
                await asyncio.wait_for(boot.control_writer.drain(), timeout=5.0)
                raw_reply = await _readline_bounded(
                    boot.control_reader,
                    max_bytes=MAX_CONTROL_REPLY_BYTES,
                    timeout_s=(timeout_ms / 1000.0) + 10.0,
                )
            except _ControlFrameTooLargeError as exc:
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=False)
                raise FetchError(
                    code="response_too_large",
                    url=url,
                    message=str(exc),
                ) from exc
            except (_ControlDisconnectError, ConnectionError, OSError) as exc:
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=False)
                last_disconnect = exc
                if attempt == 0:
                    logger.warning(
                        "faren-browser daemon disconnected mid-fetch for %s (%s); "
                        "restarting container and retrying once",
                        url,
                        exc,
                    )
                    continue
                raise FetchError(
                    code="network_error",
                    url=url,
                    message=f"faren-browser daemon crashed during fetch: {exc}",
                ) from exc
            except TimeoutError as exc:
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=False)
                raise FetchError(
                    code="timeout",
                    url=url,
                    message=f"Browser fetch timed out after {timeout_ms} ms",
                ) from exc

            try:
                decoded_obj: Any = json.loads(raw_reply)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=False)
                raise FetchError(
                    code="network_error",
                    url=url,
                    message=f"Browser daemon sent invalid JSON reply: {exc}",
                ) from exc

            if not isinstance(decoded_obj, dict) or not isinstance(decoded_obj.get("ok"), bool):
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=False)
                raise FetchError(
                    code="network_error",
                    url=url,
                    message="Browser daemon reply missing boolean 'ok' discriminator",
                )

            if decoded_obj["ok"] is False:
                try:
                    err_reply = BrowserErrorReply.model_validate(decoded_obj)
                except ValidationError as exc:
                    async with self._lifecycle_lock:
                        await self._teardown_boot(boot, graceful=False)
                    raise FetchError(
                        code="network_error",
                        url=url,
                        message=f"Invalid browser daemon error reply: {exc}",
                    ) from exc
                if err_reply.id != req_id:
                    async with self._lifecycle_lock:
                        await self._teardown_boot(boot, graceful=False)
                    raise FetchError(
                        code="network_error",
                        url=url,
                        message="Browser daemon reply id mismatch",
                    )
                raise FetchError(
                    code=_map_daemon_error_code(err_reply.error_code),
                    url=url,
                    message=err_reply.error,
                )

            try:
                fetch_reply = BrowserFetchReply.model_validate(decoded_obj)
            except ValidationError as exc:
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=False)
                raise FetchError(
                    code="network_error",
                    url=url,
                    message=f"Invalid browser daemon fetch reply: {exc}",
                ) from exc

            if fetch_reply.id != req_id:
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=False)
                raise FetchError(
                    code="network_error",
                    url=url,
                    message="Browser daemon fetch reply id mismatch",
                )

            boot.pages_served = max(boot.pages_served + 1, fetch_reply.pages_served)
            if boot.pages_served >= self._config.recycle_every_pages:
                async with self._lifecycle_lock:
                    await self._teardown_boot(boot, graceful=True)

            if not (200 <= fetch_reply.status_code < 300):
                raise FetchError(
                    code="http_status",
                    url=fetch_reply.url,
                    status_code=fetch_reply.status_code,
                    message=f"Browser received HTTP {fetch_reply.status_code}",
                )

            raw_html = base64.b64decode(fetch_reply.html_b64, validate=True)
            if len(raw_html) > self._policy.max_response_bytes:
                raise FetchError(
                    code="response_too_large",
                    url=fetch_reply.url,
                    message=(
                        f"Rendered HTML ({len(raw_html)} bytes) exceeds "
                        f"max_response_bytes ({self._policy.max_response_bytes})"
                    ),
                )

            captured_xhrs: list[FetchedXHR] = []
            total_xhr_bytes = 0
            for item in fetch_reply.captured_xhr[:MAX_CAPTURED_XHR_PER_DOC]:
                xhr_bytes = base64.b64decode(item.body_b64, validate=True)
                if len(xhr_bytes) > MAX_CAPTURED_XHR_ITEM_BYTES:
                    continue
                if total_xhr_bytes + len(xhr_bytes) > MAX_CAPTURED_XHR_TOTAL_BYTES:
                    break
                total_xhr_bytes += len(xhr_bytes)
                captured_xhrs.append(
                    FetchedXHR(
                        url=item.url,
                        method=item.method,
                        status_code=item.status_code,
                        content_type=item.content_type,
                        raw_bytes=xhr_bytes,
                        body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
                    )
                )

            return FetchedDocument(
                url=fetch_reply.url,
                status_code=fetch_reply.status_code,
                content_type=fetch_reply.content_type.strip() or _DEFAULT_CONTENT_TYPE,
                raw_bytes=raw_html,
                sha256=hashlib.sha256(raw_html).hexdigest(),
                captured_xhr=tuple(captured_xhrs),
            )

        raise FetchError(
            code="network_error",
            url=url,
            message=f"faren-browser daemon failed: {last_disconnect}",
        )

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        """Execute a declarative Tier-3 ``browser`` ``FetchPlan`` under ``Semaphore(1)``."""
        if plan.tier != "browser":
            raise FetchError(
                code="unsupported_tier",
                url=plan.seed_urls[0],
                message=f"BrowserFetcher only supports tier 'browser', got {plan.tier!r}",
            )
        if plan.secret_header_refs:
            raise FetchError(
                code="unsupported_tier",
                url=plan.seed_urls[0],
                message="secret_header_refs is forbidden for tier 'browser'",
            )

        timeout_ms = max(
            1_000,
            min(
                int(self._policy.total_doc_timeout_s * 1_000),
                DEFAULT_FETCH_TIMEOUT_MS,
            ),
        )

        async with self._fetch_semaphore:
            pagination = plan.pagination
            if pagination is None:
                documents: list[FetchedDocument] = []
                for seed_url in plan.seed_urls[: plan.max_pages]:
                    documents.append(
                        await self._fetch_single_url_locked(
                            seed_url, actions=plan.actions, timeout_ms=timeout_ms
                        )
                    )
                return documents

            if isinstance(pagination, UrlTemplatePagination):
                documents = []
                for page in range(pagination.start_page, pagination.end_page + 1):
                    if len(documents) >= plan.max_pages:
                        break
                    page_url = pagination.template.replace("{page}", str(page))
                    documents.append(
                        await self._fetch_single_url_locked(
                            page_url, actions=plan.actions, timeout_ms=timeout_ms
                        )
                    )
                return documents

            if not isinstance(pagination, NextLinkPagination):
                raise RuntimeError(f"Unsupported pagination rule: {type(pagination).__name__}")
            documents = []
            visited: set[str] = set()
            for seed_url in plan.seed_urls:
                next_url: str | None = seed_url
                while next_url is not None and len(documents) < plan.max_pages:
                    visit_key = urldefrag(next_url).url
                    if visit_key in visited:
                        break
                    visited.add(visit_key)
                    doc = await self._fetch_single_url_locked(
                        next_url, actions=plan.actions, timeout_ms=timeout_ms
                    )
                    visited.add(urldefrag(doc.url).url)
                    documents.append(doc)
                    if len(documents) >= plan.max_pages:
                        break
                    next_url = await asyncio.to_thread(_extract_next_link, doc, pagination.selector)
            return documents

    async def reap_orphans(self) -> list[str]:
        """Remove orphaned ``faren-browser`` containers and stale boot dirs for this instance."""
        reaped: list[str] = []
        try:
            rc, stdout, _stderr = await self._docker_exec(
                [
                    self._config.docker_bin,
                    "ps",
                    "-aq",
                    "--filter",
                    f"label={BROWSER_LABEL}",
                    "--filter",
                    f"label={BROWSER_INSTANCE_LABEL_KEY}={self._config.instance_id}",
                ],
                self._docker_helper_timeout_s,
            )
            if rc == 0:
                ids = [line.strip() for line in stdout.splitlines() if line.strip()]
                if ids:
                    await self._docker_exec(
                        [self._config.docker_bin, "rm", "-f", *ids],
                        self._docker_helper_timeout_s,
                    )
                    reaped.extend(ids)
        except (FileNotFoundError, TimeoutError, OSError) as exc:
            logger.warning("Skipping faren-browser orphan container sweep: %s", exc)

        active_boot_dir = self._boot.boot_dir if self._boot is not None else None
        await asyncio.to_thread(
            _sweep_stale_boot_dirs,
            run_base_dir=self._config.run_base_dir,
            instance_id=self._config.instance_id,
            active_boot_dir=active_boot_dir,
        )

        return reaped

    async def aclose(self) -> None:
        """Gracefully shut down the active ``faren-browser`` container, proxy, and sockets."""
        self._closed = True
        async with self._lifecycle_lock:
            boot = self._boot
            if boot is not None:
                await self._teardown_boot(boot, graceful=True)
        self._set_cached_health(
            BrowserHealthInfo(
                available=False,
                sandbox_mode="unavailable",
                reason="closed",
            )
        )


__all__ = [
    "DEFAULT_BOOT_TIMEOUT_S",
    "DEFAULT_DOCKER_HELPER_TIMEOUT_S",
    "DEFAULT_HEALTH_CACHE_TTL_S",
    "DEFAULT_SHUTDOWN_GRACE_S",
    "BrowserFetcher",
    "BrowserHealthInfo",
    "DockerExecCallable",
]
