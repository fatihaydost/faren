"""Fernet-encrypted Tier 1 source credentials, master key lifecycle, and binding validators."""

from __future__ import annotations

import json
import os
import re
import secrets as std_secrets
import sqlite3
import stat
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict

from faren.fetch.ssrf import (
    FetchPolicy,
    SSRFBlockedError,
    _is_plain_loopback,
    _normalize_dns_hostname,
)
from faren.ids import new_ulid
from faren.sources.models import (
    FetchPlan,
    SourceSpec,
    UrlTemplatePagination,
    is_forbidden_secret_header_name,
)
from faren.sources.patch import extract_fetch_plan_hosts
from faren.storage.db import Database
from faren.time import UtcDatetime, format_sqlite_utc, parse_sqlite_utc, validate_utc_datetime

FAREN_MASTER_KEY_ENV: str = "FAREN_MASTER_KEY"
FAREN_MASTER_KEY_PATH_ENV: str = "FAREN_MASTER_KEY_PATH"
DEFAULT_MASTER_KEY_PATH: Path = Path.home() / ".config" / "faren" / "master.key"

SecretKind = Literal["header", "cookie", "mcp_token"]
_VALID_SECRET_KINDS: frozenset[str] = frozenset({"header", "cookie", "mcp_token"})
TIER1_SECRET_KINDS: frozenset[str] = frozenset({"header", "cookie"})
MCP_SECRET_KINDS: frozenset[str] = frozenset({"header", "mcp_token"})
_SECRET_NAME_RE: re.Pattern[str] = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_MAX_MASTER_KEY_FILE_BYTES: int = 4096
_MAX_SECRET_VALUE_BYTES: int = 16_384
_MAX_ALLOWED_DOMAINS: int = 32


class SecretError(Exception):
    """Base error for encrypted secret management and resolution."""


class SecretKeyError(SecretError):
    """Raised when the external Fernet master key is invalid, corrupt, or has unsafe permissions."""


class SecretValidationError(SecretError):
    """Raised when secret metadata, value, or allowed_domains fail validation."""


class SecretNotFoundError(SecretError):
    """Raised when a requested secret name does not exist."""


class SecretAlreadyExistsError(SecretError):
    """Raised when attempting to create a secret with an already-existing name."""


class SecretInUseError(SecretError):
    """Raised when deleting or narrowing a secret would break an active source or MCP server."""

    def __init__(
        self,
        message: str,
        *,
        referencing_source_ids: Sequence[str] = (),
        referencing_mcp_server_ids: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.referencing_source_ids: tuple[str, ...] = tuple(sorted(set(referencing_source_ids)))
        self.referencing_mcp_server_ids: tuple[str, ...] = tuple(
            sorted(set(referencing_mcp_server_ids))
        )


class SecretDecryptionError(SecretError):
    """Raised when stored ciphertext cannot be decrypted with the active master key."""


class SecretMetadataRow(BaseModel):
    """Write-only public metadata view of a stored secret (NEVER carries plaintext/ciphertext)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    secret_id: str
    name: str
    kind: SecretKind
    allowed_domains: tuple[str, ...]
    created_at: UtcDatetime
    updated_at: UtcDatetime
    referenced_by_source_ids: tuple[str, ...] = ()
    referenced_by_mcp_server_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedSecretValue:
    """Internal decrypted secret payload used strictly by Tier 1 HTTP injection (never logged)."""

    secret_id: str
    name: str
    kind: SecretKind
    allowed_domains: frozenset[str]
    value: str = field(repr=False)


class SecretResolver(Protocol):
    """Async secret resolution protocol consumed by ``Tier1HttpFetcher``."""

    async def resolve(self, name: str) -> ResolvedSecretValue | None:
        """Return decrypted secret payload for ``name`` or ``None`` if absent."""
        ...


def _validate_fernet_key_bytes(raw_key: bytes, *, source_label: str) -> bytes:
    cleaned = raw_key.strip()
    if not cleaned:
        raise SecretKeyError(f"Master key from {source_label} is empty")
    try:
        Fernet(cleaned)
    except (ValueError, TypeError) as exc:
        raise SecretKeyError(f"Master key from {source_label} is not a valid Fernet key") from exc
    return cleaned


def _ensure_private_parent_dir(parent: Path) -> None:
    """Create missing parent directories with strict 0o700 mode without altering existing dirs."""
    missing: list[Path] = []
    current = parent
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            continue
        os.chmod(directory, 0o700)


def _fsync_directory(directory: Path) -> None:
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        return
    finally:
        os.close(dir_fd)


def _read_and_validate_key_fd(fd: int, *, path: Path) -> bytes:
    """Validate an already-opened key file descriptor via ``os.fstat(fd)`` (zero TOCTOU)."""
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise SecretKeyError(f"Master key path {str(path)!r} must be a regular file")
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        raise SecretKeyError(
            f"Master key file {str(path)!r} is owned by uid {st.st_uid}, "
            f"expected current uid {os.geteuid()}"
        )
    if (st.st_mode & 0o077) != 0:
        perm_octal = oct(stat.S_IMODE(st.st_mode))
        raise SecretKeyError(
            f"Master key file {str(path)!r} has unsafe permissions {perm_octal}; "
            "expected mode 0o600 (no group/other access)"
        )
    if st.st_size > _MAX_MASTER_KEY_FILE_BYTES:
        raise SecretKeyError(
            f"Master key file {str(path)!r} exceeds maximum size "
            f"({_MAX_MASTER_KEY_FILE_BYTES} bytes)"
        )

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(fd, 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > _MAX_MASTER_KEY_FILE_BYTES:
            raise SecretKeyError(
                f"Master key file {str(path)!r} exceeds maximum size "
                f"({_MAX_MASTER_KEY_FILE_BYTES} bytes)"
            )
        chunks.append(chunk)
    return _validate_fernet_key_bytes(b"".join(chunks), source_label=str(path))


def _atomic_create_key_file(path: Path) -> None:
    """Atomically create a new 0600 Fernet key file without clobbering any existing file."""
    if path.is_symlink() and not path.exists():
        raise SecretKeyError(f"Master key path {str(path)!r} is a broken symlink")

    _ensure_private_parent_dir(path.parent)
    new_key = Fernet.generate_key()
    tmp_path = path.parent / f".{path.name}.tmp.{os.getpid()}.{std_secrets.token_hex(8)}"
    tmp_created = False
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        tmp_created = True
        try:
            os.fchmod(fd, 0o600)
            payload = new_key + b"\n"
            written = 0
            while written < len(payload):
                written += os.write(fd, payload[written:])
            os.fsync(fd)
        finally:
            os.close(fd)

        try:
            os.link(tmp_path, path)
        except FileExistsError:
            # Another process created the key concurrently; caller will open & validate it.
            return
        except OSError:
            # Fallback for filesystems that disallow hard links while still refusing overwrite.
            try:
                direct_fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                return
            try:
                os.fchmod(direct_fd, 0o600)
                payload = new_key + b"\n"
                written = 0
                while written < len(payload):
                    written += os.write(direct_fd, payload[written:])
                os.fsync(direct_fd)
            finally:
                os.close(direct_fd)
        _fsync_directory(path.parent)
    finally:
        if tmp_created:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _load_or_create_key_file(path: Path) -> bytes:
    resolved = path.expanduser()
    try:
        fd = os.open(resolved, os.O_RDONLY)
    except FileNotFoundError:
        _atomic_create_key_file(resolved)
        try:
            fd = os.open(resolved, os.O_RDONLY)
        except OSError as exc:
            raise SecretKeyError(
                f"Failed to open master key file {str(resolved)!r}: {exc}"
            ) from exc
    except OSError as exc:
        raise SecretKeyError(f"Failed to open master key file {str(resolved)!r}: {exc}") from exc

    try:
        return _read_and_validate_key_fd(fd, path=resolved)
    finally:
        os.close(fd)


def load_or_create_master_key(
    *,
    master_key_path: Path | None = None,
    is_memory_db: bool = False,
) -> bytes:
    """Resolve the Fernet master key following strict M5 S1/C4 precedence.

    Precedence:
    1. Explicit ``master_key_path`` argument (auto-created atomically at 0600 if missing).
    2. ``FAREN_MASTER_KEY`` environment variable (validated via ``Fernet``).
    3. ``FAREN_MASTER_KEY_PATH`` environment variable.
    4. If ``is_memory_db`` is True: fresh ephemeral in-memory key (never touches host files).
    5. ``DEFAULT_MASTER_KEY_PATH`` (``~/.config/faren/master.key``).
    """
    if master_key_path is not None:
        return _load_or_create_key_file(master_key_path)

    env_key = os.environ.get(FAREN_MASTER_KEY_ENV)
    if env_key is not None and env_key != "":
        try:
            raw_env_bytes = env_key.encode("ascii")
        except UnicodeEncodeError as exc:
            raise SecretKeyError(
                f"{FAREN_MASTER_KEY_ENV} must contain ASCII Fernet key bytes"
            ) from exc
        return _validate_fernet_key_bytes(raw_env_bytes, source_label=FAREN_MASTER_KEY_ENV)

    env_path = os.environ.get(FAREN_MASTER_KEY_PATH_ENV, "").strip()
    if env_path:
        return _load_or_create_key_file(Path(env_path))

    if is_memory_db:
        return Fernet.generate_key()

    return _load_or_create_key_file(DEFAULT_MASTER_KEY_PATH)


def extract_allowed_loopback_ips(policy: FetchPolicy) -> frozenset[str]:
    """Extract canonical loopback IP strings configured in ``policy.dev_loopback_allow``."""
    return frozenset(ip for ip, _port in policy.dev_loopback_allow)


def validate_secret_name(name: str) -> str:
    """Validate a write-only secret slug name (``^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$``)."""
    if not isinstance(name, str) or _SECRET_NAME_RE.fullmatch(name) is None:
        raise SecretValidationError(
            f"Invalid secret name {name!r}; expected 1-64 characters matching "
            "'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$'"
        )
    return name


def validate_secret_kind(kind: str) -> SecretKind:
    """Validate secret kind (``'header'``, ``'cookie'``, or ``'mcp_token'``)."""
    if kind == "header":
        return "header"
    if kind == "cookie":
        return "cookie"
    if kind == "mcp_token":
        return "mcp_token"
    raise SecretValidationError(
        f"Unsupported secret kind {kind!r}; expected 'header', 'cookie', or 'mcp_token'"
    )


def validate_secret_value(value: str) -> str:
    """Reject empty values, CR/LF/NUL/control bytes, and oversized secret values."""
    if not isinstance(value, str) or not value or not value.strip():
        raise SecretValidationError("Secret value must not be empty or whitespace-only")
    if "\r" in value or "\n" in value or "\x00" in value:
        raise SecretValidationError("Secret value must not contain CR, LF, or NUL characters")
    if any((ord(ch) < 0x20 and ch != "\t") or 0x7F <= ord(ch) <= 0x9F for ch in value):
        raise SecretValidationError("Secret value must not contain control characters")
    if len(value.encode("utf-8")) > _MAX_SECRET_VALUE_BYTES:
        raise SecretValidationError(
            f"Secret value exceeds maximum allowed size ({_MAX_SECRET_VALUE_BYTES} bytes)"
        )
    return value


def normalize_allowed_domain(
    raw_domain: str,
    *,
    allowed_loopback_ips: frozenset[str] = frozenset(),
) -> str:
    """Validate and normalize one exact hostname (or allowlisted loopback IP) for secret binding."""
    if not isinstance(raw_domain, str) or not raw_domain or raw_domain != raw_domain.strip():
        raise SecretValidationError(
            f"Allowed domain {raw_domain!r} must be a non-empty hostname without outer whitespace"
        )
    if any(ch.isspace() or ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in raw_domain):
        raise SecretValidationError(
            f"Allowed domain {raw_domain!r} must not contain whitespace or control characters"
        )
    if any(ch in raw_domain for ch in ("*", "/", "\\", "?", "#", "@", "%")):
        raise SecretValidationError(
            f"Allowed domain {raw_domain!r} must be an exact hostname without wildcards, "
            "schemes, paths, or userinfo"
        )

    parsed_ip: IPv4Address | IPv6Address | None = None
    try:
        parsed_ip = ip_address(raw_domain)
    except ValueError:
        parsed_ip = None

    if parsed_ip is not None:
        canonical_ip = str(parsed_ip)
        if _is_plain_loopback(parsed_ip) and canonical_ip in allowed_loopback_ips:
            return canonical_ip
        raise SecretValidationError(
            f"IP literal {raw_domain!r} is not permitted in allowed_domains "
            "(only exact DNS hostnames or configured dev loopback IPs are allowed)"
        )

    if ":" in raw_domain or "[" in raw_domain or "]" in raw_domain:
        raise SecretValidationError(
            f"Allowed domain {raw_domain!r} must not include a port or brackets"
        )

    try:
        normalized = _normalize_dns_hostname(f"https://{raw_domain}", raw_domain)
    except SSRFBlockedError as exc:
        raise SecretValidationError(f"Invalid allowed domain {raw_domain!r}: {exc.reason}") from exc

    # Reject non-canonical numeric IPv4 shorthands (e.g. "127.1", "2130706433").
    labels = normalized.split(".")
    if labels[-1].isdigit():
        raise SecretValidationError(
            f"Numeric IP shorthand {raw_domain!r} is not permitted in allowed_domains"
        )
    if len(labels) < 2:
        raise SecretValidationError(
            f"Allowed domain {raw_domain!r} must be a fully-qualified domain name"
        )
    return normalized


def normalize_allowed_domains(
    domains: Sequence[str],
    *,
    allowed_loopback_ips: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Validate, normalize, and deduplicate a non-empty list of exact allowed domains."""
    if not domains:
        raise SecretValidationError("allowed_domains must contain at least one exact hostname")
    if len(domains) > _MAX_ALLOWED_DOMAINS:
        raise SecretValidationError(
            f"allowed_domains exceeds maximum allowed count ({_MAX_ALLOWED_DOMAINS})"
        )
    normalized = sorted(
        {
            normalize_allowed_domain(raw, allowed_loopback_ips=allowed_loopback_ips)
            for raw in domains
        }
    )
    return tuple(normalized)


def is_header_compatible_with_kind(header_name: str, kind: SecretKind) -> bool:
    """Return True iff ``header_name`` is permitted for a Tier 1 HTTP source secret of ``kind``."""
    if kind not in TIER1_SECRET_KINDS:
        return False
    if is_forbidden_secret_header_name(header_name):
        return False
    is_cookie = header_name.strip().lower() == "cookie"
    if kind == "cookie":
        return is_cookie
    return not is_cookie


def is_mcp_auth_header_compatible_with_kind(header_name: str, kind: SecretKind) -> bool:
    """Return True iff ``header_name`` is permitted for an MCP server auth secret of ``kind``."""
    if kind not in MCP_SECRET_KINDS:
        return False
    if is_forbidden_secret_header_name(header_name):
        return False
    return header_name.strip().lower() != "cookie"


def _parse_url_scheme_host_port(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    raw_host = (parsed.hostname or "").strip()
    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    try:
        canonical_host = str(ip_address(raw_host))
    except ValueError:
        try:
            canonical_host = _normalize_dns_hostname(url, raw_host)
        except SSRFBlockedError:
            canonical_host = raw_host.rstrip(".").lower()
    return scheme, canonical_host, port


def extract_url_canonical_host(url: str) -> str:
    """Return canonical lowercase hostname or canonical IP string for ``url``."""
    _scheme, canonical_host, _port = _parse_url_scheme_host_port(url)
    return canonical_host


def validate_secret_header_bindings_for_plan(
    conn: sqlite3.Connection,
    fetch_plan: FetchPlan,
    *,
    policy: FetchPolicy,
) -> list[str]:
    """Validate all ``secret_header_refs`` of ``fetch_plan`` against persisted ``secrets`` (C2/C5).

    Runs synchronously inside the caller's SQLite transaction so manual edit/rollback commits
    cannot suffer TOCTOU races against concurrent ``PUT``/``DELETE /api/secrets/{name}``.
    """
    if not fetch_plan.secret_header_refs:
        return []

    errors: list[str] = []
    if fetch_plan.tier == "browser":
        errors.append("secret_header_refs is forbidden when fetch_plan.tier is 'browser'")
        return errors

    urls: list[str] = list(fetch_plan.seed_urls)
    if isinstance(fetch_plan.pagination, UrlTemplatePagination):
        urls.append(
            fetch_plan.pagination.template.replace("{page}", str(fetch_plan.pagination.start_page))
        )

    plan_hosts: set[str] = set()
    for url in urls:
        scheme, canonical_host, port = _parse_url_scheme_host_port(url)
        plan_hosts.add(canonical_host)
        if scheme != "https":
            is_dev_loopback = False
            try:
                parsed_ip = ip_address(canonical_host)
                is_dev_loopback = (
                    _is_plain_loopback(parsed_ip)
                    and (str(parsed_ip), port) in policy.dev_loopback_allow
                )
            except ValueError:
                is_dev_loopback = False
            if not is_dev_loopback:
                errors.append(
                    f"Secret header injection requires https:// for {url!r} "
                    "(plain http:// is only allowed for configured dev loopback origins)"
                )

    for header_name, secret_name in fetch_plan.secret_header_refs.items():
        if is_forbidden_secret_header_name(header_name):
            errors.append(f"HTTP header {header_name!r} is forbidden for secret binding")
            continue
        row = conn.execute(
            "SELECT kind, allowed_domains_json FROM secrets WHERE name = ?",
            (secret_name,),
        ).fetchone()
        if row is None:
            errors.append(f"Referenced secret {secret_name!r} does not exist")
            continue
        raw_kind = str(row["kind"])
        if raw_kind not in TIER1_SECRET_KINDS:
            errors.append(
                f"Secret {secret_name!r} has kind={raw_kind!r} which is not permitted for "
                "Tier 1 HTTP sources (expected 'header' or 'cookie')"
            )
            continue
        kind: SecretKind = "header" if raw_kind == "header" else "cookie"
        if not is_header_compatible_with_kind(header_name, kind):
            if kind == "cookie":
                errors.append(
                    f"Secret {secret_name!r} has kind='cookie' and can only bind to 'Cookie' "
                    f"(got {header_name!r})"
                )
            else:
                errors.append(
                    f"Secret {secret_name!r} has kind='header' and cannot bind to 'Cookie'"
                )
            continue
        allowed_domains = frozenset(json.loads(str(row["allowed_domains_json"])))
        for host in sorted(plan_hosts):
            if host not in allowed_domains:
                errors.append(
                    f"Secret {secret_name!r} is not authorized for host {host!r} "
                    f"(allowed_domains={sorted(allowed_domains)!r})"
                )

    return errors


def _load_active_source_specs_for_secret_refs(
    conn: sqlite3.Connection,
) -> list[tuple[str, SourceSpec]]:
    rows = conn.execute(
        """
        SELECT s.source_id, ss.spec_json
        FROM sources s
        JOIN source_specs ss
          ON ss.source_id = s.source_id
         AND s.active_spec_version IS NOT NULL
         AND ss.version = s.active_spec_version
        ORDER BY s.source_id ASC
        """
    ).fetchall()
    result: list[tuple[str, SourceSpec]] = []
    for row in rows:
        spec = SourceSpec.model_validate_json(str(row["spec_json"]))
        if spec.fetch_plan.secret_header_refs:
            result.append((str(row["source_id"]), spec))
    return result


def _load_mcp_servers_for_secret_refs(
    conn: sqlite3.Connection,
) -> list[tuple[str, str, str, str]]:
    """Return ``(server_id, endpoint_url, auth_secret_name, auth_header_name)`` rows."""
    table_check = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mcp_servers'"
    ).fetchone()
    if table_check is None:
        return []
    rows = conn.execute(
        """
        SELECT server_id, endpoint_url, auth_secret_name, auth_header_name
        FROM mcp_servers
        WHERE auth_secret_name IS NOT NULL
        ORDER BY server_id ASC
        """
    ).fetchall()
    return [
        (
            str(row["server_id"]),
            str(row["endpoint_url"]),
            str(row["auth_secret_name"]),
            str(row["auth_header_name"]),
        )
        for row in rows
    ]


def _row_to_metadata(
    row: sqlite3.Row,
    *,
    referenced_by_source_ids: Sequence[str] = (),
    referenced_by_mcp_server_ids: Sequence[str] = (),
) -> SecretMetadataRow:
    raw_kind = validate_secret_kind(str(row["kind"]))
    raw_domains = json.loads(str(row["allowed_domains_json"]))
    domains = tuple(str(item) for item in raw_domains)
    return SecretMetadataRow(
        secret_id=str(row["secret_id"]),
        name=str(row["name"]),
        kind=raw_kind,
        allowed_domains=domains,
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
        referenced_by_source_ids=tuple(sorted(set(referenced_by_source_ids))),
        referenced_by_mcp_server_ids=tuple(sorted(set(referenced_by_mcp_server_ids))),
    )


class SecretStore:
    """Transactional Fernet-encrypted store for the ``secrets`` SQLite table."""

    def __init__(self, master_key: bytes) -> None:
        validated_key = _validate_fernet_key_bytes(master_key, source_label="SecretStore")
        self._fernet = Fernet(validated_key)

    def encrypt(self, plaintext: str) -> str:
        """Validate and encrypt ``plaintext`` into an ASCII Fernet token."""
        validated = validate_secret_value(plaintext)
        return self._fernet.encrypt(validated.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt an ASCII Fernet token back to plaintext UTF-8."""
        try:
            raw = self._fernet.decrypt(ciphertext.encode("ascii"))
            return raw.decode("utf-8")
        except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
            raise SecretDecryptionError(
                "Stored secret ciphertext could not be decrypted with the active master key"
            ) from exc

    def create(
        self,
        conn: sqlite3.Connection,
        *,
        name: str,
        kind: SecretKind,
        value: str,
        allowed_domains: Sequence[str],
        allowed_loopback_ips: frozenset[str] = frozenset(),
        now: datetime | None = None,
    ) -> SecretMetadataRow:
        """Create a new encrypted secret row; never returns plaintext or ciphertext."""
        clean_name = validate_secret_name(name)
        clean_kind = validate_secret_kind(kind)
        clean_domains = normalize_allowed_domains(
            allowed_domains,
            allowed_loopback_ips=allowed_loopback_ips,
        )
        ciphertext = self.encrypt(value)
        ts = validate_utc_datetime(now if now is not None else datetime.now(UTC))
        ts_iso = format_sqlite_utc(ts)
        secret_id = f"sec_{new_ulid(int(ts.timestamp() * 1000))}"
        domains_json = json.dumps(list(clean_domains), ensure_ascii=False)

        try:
            conn.execute(
                """
                INSERT INTO secrets (
                    secret_id, name, kind, allowed_domains_json, ciphertext, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (secret_id, clean_name, clean_kind, domains_json, ciphertext, ts_iso, ts_iso),
            )
        except sqlite3.IntegrityError as exc:
            raise SecretAlreadyExistsError(f"Secret {clean_name!r} already exists") from exc

        return SecretMetadataRow(
            secret_id=secret_id,
            name=clean_name,
            kind=clean_kind,
            allowed_domains=clean_domains,
            created_at=ts,
            updated_at=ts,
            referenced_by_source_ids=(),
        )

    def update(
        self,
        conn: sqlite3.Connection,
        *,
        name: str,
        kind: SecretKind | None = None,
        value: str | None = None,
        allowed_domains: Sequence[str] | None = None,
        allowed_loopback_ips: frozenset[str] = frozenset(),
        now: datetime | None = None,
    ) -> tuple[SecretMetadataRow, str | None]:
        """Rotate value and/or update ``kind``/``allowed_domains`` with transactional ref checks."""
        clean_name = validate_secret_name(name)
        existing = conn.execute(
            """
            SELECT secret_id, name, kind, allowed_domains_json, ciphertext, created_at, updated_at
            FROM secrets
            WHERE name = ?
            """,
            (clean_name,),
        ).fetchone()
        if existing is None:
            raise SecretNotFoundError(f"Secret {clean_name!r} was not found")

        effective_kind = (
            validate_secret_kind(kind)
            if kind is not None
            else validate_secret_kind(str(existing["kind"]))
        )
        effective_domains = (
            normalize_allowed_domains(
                allowed_domains,
                allowed_loopback_ips=allowed_loopback_ips,
            )
            if allowed_domains is not None
            else tuple(str(item) for item in json.loads(str(existing["allowed_domains_json"])))
        )

        # Transactional reference integrity check (M5 C2 + M6a C1/M2): ensure rotating kind or
        # narrowing allowed_domains does not break any active source or MCP server.
        referencing_source_ids: list[str] = []
        violating_source_ids: list[str] = []
        referencing_mcp_ids: list[str] = []
        violating_mcp_ids: list[str] = []
        violation_details: list[str] = []
        allowed_set = frozenset(effective_domains)

        for source_id, spec in _load_active_source_specs_for_secret_refs(conn):
            matched_headers = [
                header
                for header, ref_name in spec.fetch_plan.secret_header_refs.items()
                if ref_name == clean_name
            ]
            if not matched_headers:
                continue
            referencing_source_ids.append(source_id)
            source_violated = False
            for header in matched_headers:
                if not is_header_compatible_with_kind(header, effective_kind):
                    source_violated = True
                    violation_details.append(
                        f"source {source_id} binds header {header!r} incompatible with "
                        f"kind={effective_kind!r}"
                    )
            for host in sorted(extract_fetch_plan_hosts(spec.fetch_plan)):
                try:
                    canonical_host = str(ip_address(host))
                except ValueError:
                    canonical_host = host
                if canonical_host not in allowed_set:
                    source_violated = True
                    violation_details.append(
                        f"source {source_id} fetches host {canonical_host!r} outside "
                        "new allowed_domains"
                    )
            if source_violated:
                violating_source_ids.append(source_id)

        for (
            server_id,
            endpoint_url,
            ref_name,
            auth_header_name,
        ) in _load_mcp_servers_for_secret_refs(conn):
            if ref_name != clean_name:
                continue
            referencing_mcp_ids.append(server_id)
            mcp_violated = False
            if not is_mcp_auth_header_compatible_with_kind(auth_header_name, effective_kind):
                mcp_violated = True
                violation_details.append(
                    f"mcp server {server_id} uses header {auth_header_name!r} incompatible with "
                    f"kind={effective_kind!r}"
                )
            endpoint_host = extract_url_canonical_host(endpoint_url)
            if endpoint_host not in allowed_set:
                mcp_violated = True
                violation_details.append(
                    f"mcp server {server_id} targets host {endpoint_host!r} outside "
                    "new allowed_domains"
                )
            if mcp_violated:
                violating_mcp_ids.append(server_id)

        if violating_source_ids or violating_mcp_ids:
            raise SecretInUseError(
                f"Cannot update secret {clean_name!r}: {'; '.join(violation_details)}",
                referencing_source_ids=violating_source_ids,
                referencing_mcp_server_ids=violating_mcp_ids,
            )

        rotated_plaintext: str | None = None
        new_ciphertext = str(existing["ciphertext"])
        if value is not None:
            rotated_plaintext = validate_secret_value(value)
            new_ciphertext = self.encrypt(rotated_plaintext)

        ts = validate_utc_datetime(now if now is not None else datetime.now(UTC))
        ts_iso = format_sqlite_utc(ts)
        domains_json = json.dumps(list(effective_domains), ensure_ascii=False)
        conn.execute(
            """
            UPDATE secrets
            SET kind = ?, allowed_domains_json = ?, ciphertext = ?, updated_at = ?
            WHERE name = ?
            """,
            (effective_kind, domains_json, new_ciphertext, ts_iso, clean_name),
        )

        metadata = SecretMetadataRow(
            secret_id=str(existing["secret_id"]),
            name=clean_name,
            kind=effective_kind,
            allowed_domains=effective_domains,
            created_at=parse_sqlite_utc(str(existing["created_at"])),
            updated_at=ts,
            referenced_by_source_ids=tuple(sorted(set(referencing_source_ids))),
            referenced_by_mcp_server_ids=tuple(sorted(set(referencing_mcp_ids))),
        )
        return metadata, rotated_plaintext

    def delete(self, conn: sqlite3.Connection, *, name: str) -> SecretMetadataRow:
        """Delete a secret iff zero active sources and zero MCP servers reference it."""
        clean_name = validate_secret_name(name)
        existing = conn.execute(
            """
            SELECT secret_id, name, kind, allowed_domains_json, created_at, updated_at
            FROM secrets
            WHERE name = ?
            """,
            (clean_name,),
        ).fetchone()
        if existing is None:
            raise SecretNotFoundError(f"Secret {clean_name!r} was not found")

        referencing_source_ids = [
            source_id
            for source_id, spec in _load_active_source_specs_for_secret_refs(conn)
            if clean_name in spec.fetch_plan.secret_header_refs.values()
        ]
        referencing_mcp_ids = [
            server_id
            for server_id, _url, ref_name, _hdr in _load_mcp_servers_for_secret_refs(conn)
            if ref_name == clean_name
        ]
        if referencing_source_ids or referencing_mcp_ids:
            parts: list[str] = []
            if referencing_source_ids:
                parts.append(f"active source(s) {', '.join(referencing_source_ids)}")
            if referencing_mcp_ids:
                parts.append(f"MCP server(s) {', '.join(referencing_mcp_ids)}")
            raise SecretInUseError(
                f"Cannot delete secret {clean_name!r}: still referenced by {' and '.join(parts)}",
                referencing_source_ids=referencing_source_ids,
                referencing_mcp_server_ids=referencing_mcp_ids,
            )

        conn.execute("DELETE FROM secrets WHERE name = ?", (clean_name,))
        return _row_to_metadata(
            existing,
            referenced_by_source_ids=(),
            referenced_by_mcp_server_ids=(),
        )

    def get_metadata(self, conn: sqlite3.Connection, *, name: str) -> SecretMetadataRow | None:
        """Return write-only metadata for ``name`` including source & MCP server refs."""
        clean_name = validate_secret_name(name)
        row = conn.execute(
            """
            SELECT secret_id, name, kind, allowed_domains_json, created_at, updated_at
            FROM secrets
            WHERE name = ?
            """,
            (clean_name,),
        ).fetchone()
        if row is None:
            return None
        source_refs = [
            source_id
            for source_id, spec in _load_active_source_specs_for_secret_refs(conn)
            if clean_name in spec.fetch_plan.secret_header_refs.values()
        ]
        mcp_refs = [
            server_id
            for server_id, _url, ref_name, _hdr in _load_mcp_servers_for_secret_refs(conn)
            if ref_name == clean_name
        ]
        return _row_to_metadata(
            row,
            referenced_by_source_ids=source_refs,
            referenced_by_mcp_server_ids=mcp_refs,
        )

    def list_metadata(self, conn: sqlite3.Connection) -> list[SecretMetadataRow]:
        """Return metadata for all secrets ordered by ``name ASC`` with source & MCP refs."""
        rows = conn.execute(
            """
            SELECT secret_id, name, kind, allowed_domains_json, created_at, updated_at
            FROM secrets
            ORDER BY name ASC
            """
        ).fetchall()
        source_refs_by_secret: dict[str, list[str]] = {}
        for source_id, spec in _load_active_source_specs_for_secret_refs(conn):
            for secret_name in set(spec.fetch_plan.secret_header_refs.values()):
                source_refs_by_secret.setdefault(secret_name, []).append(source_id)
        mcp_refs_by_secret: dict[str, list[str]] = {}
        for server_id, _url, secret_name, _hdr in _load_mcp_servers_for_secret_refs(conn):
            mcp_refs_by_secret.setdefault(secret_name, []).append(server_id)
        return [
            _row_to_metadata(
                row,
                referenced_by_source_ids=source_refs_by_secret.get(str(row["name"]), ()),
                referenced_by_mcp_server_ids=mcp_refs_by_secret.get(str(row["name"]), ()),
            )
            for row in rows
        ]

    def resolve_secret(self, conn: sqlite3.Connection, *, name: str) -> ResolvedSecretValue | None:
        """Decrypt and return internal secret payload for Tier 1 HTTP request injection."""
        row = conn.execute(
            """
            SELECT secret_id, name, kind, allowed_domains_json, ciphertext
            FROM secrets
            WHERE name = ?
            """,
            (name,),
        ).fetchone()
        if row is None:
            return None
        kind = validate_secret_kind(str(row["kind"]))
        allowed_domains = frozenset(
            str(item) for item in json.loads(str(row["allowed_domains_json"]))
        )
        plaintext = self.decrypt(str(row["ciphertext"]))
        return ResolvedSecretValue(
            secret_id=str(row["secret_id"]),
            name=str(row["name"]),
            kind=kind,
            allowed_domains=allowed_domains,
            value=plaintext,
        )

    def list_all_plaintext_for_redaction(self, conn: sqlite3.Connection) -> tuple[str, ...]:
        """Decrypt all stored secrets strictly for process-wide ``SecretRedactionRegistry`` init."""
        rows = conn.execute("SELECT ciphertext FROM secrets ORDER BY name ASC").fetchall()
        plaintexts = [self.decrypt(str(row["ciphertext"])) for row in rows]
        return tuple(plaintexts)


class DatabaseSecretResolver:
    """Async ``SecretResolver`` backed by ``Database`` and ``SecretStore``."""

    def __init__(self, db: Database, store: SecretStore) -> None:
        self._db = db
        self._store = store

    async def resolve(self, name: str) -> ResolvedSecretValue | None:
        return await self._db.run(lambda conn: self._store.resolve_secret(conn, name=name))


__all__ = [
    "DEFAULT_MASTER_KEY_PATH",
    "FAREN_MASTER_KEY_ENV",
    "FAREN_MASTER_KEY_PATH_ENV",
    "MCP_SECRET_KINDS",
    "TIER1_SECRET_KINDS",
    "DatabaseSecretResolver",
    "ResolvedSecretValue",
    "SecretAlreadyExistsError",
    "SecretDecryptionError",
    "SecretError",
    "SecretInUseError",
    "SecretKeyError",
    "SecretKind",
    "SecretMetadataRow",
    "SecretNotFoundError",
    "SecretResolver",
    "SecretStore",
    "SecretValidationError",
    "extract_allowed_loopback_ips",
    "extract_url_canonical_host",
    "is_header_compatible_with_kind",
    "is_mcp_auth_header_compatible_with_kind",
    "load_or_create_master_key",
    "normalize_allowed_domain",
    "normalize_allowed_domains",
    "validate_secret_header_bindings_for_plan",
    "validate_secret_kind",
    "validate_secret_name",
    "validate_secret_value",
]
