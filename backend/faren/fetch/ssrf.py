"""Pure L1 default-deny SSRF policy, IP classifier, and DNS resolution validator."""

from __future__ import annotations

import asyncio
import math
import socket
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from typing import Literal, Protocol
from urllib.parse import urlsplit

FAREN_DEV_LOOPBACK_ORIGINS_ENV: str = "FAREN_DEV_LOOPBACK_ORIGINS"

_CGNAT_NETWORK: IPv4Network = IPv4Network("100.64.0.0/10")
_NAT64_WELL_KNOWN_PREFIX: IPv6Network = IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_USE_PREFIX: IPv6Network = IPv6Network("64:ff9b:1::/48")
_ALLOWED_DNS_HOST_CHARS: frozenset[str] = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-_")


class SSRFBlockedError(Exception):
    """Raised when a URL or resolved IP address is denied by FarenAI's SSRF policy."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"SSRF blocked for {url!r}: {reason}")


def _has_control_char(value: str) -> bool:
    return any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _has_whitespace_or_control(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _is_plain_loopback(ip: IPv4Address | IPv6Address) -> bool:
    """Return True only for pure IPv4 loopback (127.0.0.0/8) or pure IPv6 loopback (::1)."""
    if isinstance(ip, IPv6Address) and (ip.scope_id is not None or ip.ipv4_mapped is not None):
        return False
    return ip.is_loopback


def _validate_port_int(port: int, *, label: str) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"Invalid {label} {port!r}; expected integer in 1..65535")
    return port


def _validate_positive_finite_timeout(value: float, *, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"Invalid {label} {value!r}; expected positive finite number")


@dataclass(frozen=True)
class FetchPolicy:
    """Immutable SSRF and HTTP fetch boundary configuration."""

    dev_loopback_allow: frozenset[tuple[str, int]] = frozenset()
    max_redirects: int = 5
    max_response_bytes: int = 10_485_760
    connect_timeout_s: float = 5.0
    read_timeout_s: float = 15.0
    total_doc_timeout_s: float = 30.0

    def __post_init__(self) -> None:
        if not isinstance(self.dev_loopback_allow, frozenset):
            raise ValueError("dev_loopback_allow must be a frozenset of (ip, port) tuples")

        normalized_allow: set[tuple[str, int]] = set()
        for entry in self.dev_loopback_allow:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError(f"Invalid dev_loopback_allow entry {entry!r}; expected (ip, port)")
            raw_ip, raw_port = entry
            if not isinstance(raw_ip, str) or "%" in raw_ip:
                raise ValueError(f"Invalid loopback IP literal {raw_ip!r}")
            try:
                parsed_ip = ip_address(raw_ip)
            except ValueError as exc:
                raise ValueError(
                    f"dev_loopback_allow requires literal loopback IP, got {raw_ip!r}"
                ) from exc
            if not _is_plain_loopback(parsed_ip):
                raise ValueError(
                    f"dev_loopback_allow only permits plain loopback IPs, got {raw_ip!r}"
                )
            valid_port = _validate_port_int(raw_port, label="dev_loopback_allow port")
            normalized_allow.add((str(parsed_ip), valid_port))

        object.__setattr__(self, "dev_loopback_allow", frozenset(normalized_allow))

        if (
            isinstance(self.max_redirects, bool)
            or not isinstance(self.max_redirects, int)
            or self.max_redirects < 0
        ):
            raise ValueError(
                f"max_redirects must be a non-negative integer, got {self.max_redirects!r}"
            )
        if (
            isinstance(self.max_response_bytes, bool)
            or not isinstance(self.max_response_bytes, int)
            or self.max_response_bytes <= 0
        ):
            raise ValueError(
                f"max_response_bytes must be a positive integer, got {self.max_response_bytes!r}"
            )
        _validate_positive_finite_timeout(self.connect_timeout_s, label="connect_timeout_s")
        _validate_positive_finite_timeout(self.read_timeout_s, label="read_timeout_s")
        _validate_positive_finite_timeout(self.total_doc_timeout_s, label="total_doc_timeout_s")


@dataclass(frozen=True)
class ResolvedTarget:
    """Validated HTTP(S) target with pinned canonical IP and normalized Host/SNI values."""

    url: str
    scheme: Literal["http", "https"]
    host: str
    port: int
    pinned_ip: str
    host_header: str


class DNSResolver(Protocol):
    """Async DNS resolution protocol injected into SSRF URL validation."""

    async def resolve(self, host: str, port: int) -> list[str]:
        """Resolve host for a TCP connection on port, returning ordered IP strings."""
        ...


class SystemDNSResolver:
    """System DNS resolver backed by asyncio's event-loop getaddrinfo."""

    async def resolve(self, host: str, port: int) -> list[str]:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(
            host,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
        seen: dict[str, None] = {}
        for family, _socktype, _proto, _canonname, sockaddr in infos:
            if family in (socket.AF_INET, socket.AF_INET6) and sockaddr:
                seen[str(sockaddr[0])] = None
        return list(seen)


def parse_dev_loopback_origins(
    raw: str | None,
    *,
    self_api_port: int | None = None,
) -> frozenset[tuple[str, int]]:
    """Parse FAREN_DEV_LOOPBACK_ORIGINS into canonical ``(loopback_ip, port)`` pairs.

    Accepts comma-separated literal loopback ``ip:port`` pairs such as
    ``127.0.0.1:8765,[::1]:8766``. Rejects hostnames, missing/wildcard/out-of-range
    ports, non-loopback IPs, IPv4-mapped or scoped IPv6 literals, duplicate or empty
    entries, and any origin whose port matches ``self_api_port``.
    """
    if self_api_port is not None:
        _validate_port_int(self_api_port, label="self_api_port")

    if raw is None:
        return frozenset()
    if _has_control_char(raw):
        raise ValueError(f"{FAREN_DEV_LOOPBACK_ORIGINS_ENV} contains control characters")
    if not raw.strip():
        return frozenset()

    parsed_entries: set[tuple[str, int]] = set()
    for raw_part in raw.split(","):
        entry = raw_part.strip()
        if not entry:
            raise ValueError(f"Empty entry in {FAREN_DEV_LOOPBACK_ORIGINS_ENV}: {raw!r}")
        if _has_whitespace_or_control(entry):
            raise ValueError(f"Invalid dev loopback origin {entry!r}: contains whitespace")
        if any(ch in entry for ch in ("/", "\\", "@", "?", "#", "%")):
            raise ValueError(
                f"Invalid dev loopback origin {entry!r}: expected literal ip:port only"
            )

        ip_obj: IPv4Address | IPv6Address
        if entry.startswith("["):
            sep_idx = entry.find("]:")
            if sep_idx == -1:
                raise ValueError(
                    f"Invalid IPv6 dev loopback origin {entry!r}; expected [ipv6]:port"
                )
            ip_part = entry[1:sep_idx]
            port_part = entry[sep_idx + 2 :]
            if "[" in ip_part or "]" in ip_part:
                raise ValueError(f"Invalid IPv6 dev loopback origin {entry!r}")
            try:
                ip_obj = IPv6Address(ip_part)
            except ValueError as exc:
                raise ValueError(f"Invalid IPv6 literal in dev loopback origin {entry!r}") from exc
        else:
            if "[" in entry or "]" in entry or entry.count(":") != 1:
                raise ValueError(
                    f"Invalid dev loopback origin {entry!r}; expected ipv4:port or [ipv6]:port"
                )
            ip_part, port_part = entry.split(":", 1)
            try:
                ip_obj = IPv4Address(ip_part)
            except ValueError as exc:
                raise ValueError(f"Invalid IPv4 literal in dev loopback origin {entry!r}") from exc

        if not port_part or not port_part.isascii() or not port_part.isdigit():
            raise ValueError(f"Invalid port in dev loopback origin {entry!r}")
        if port_part.startswith("0"):
            raise ValueError(f"Invalid port in dev loopback origin {entry!r}")
        port = int(port_part)
        if not (1 <= port <= 65535):
            raise ValueError(f"Port out of range in dev loopback origin {entry!r}")

        if not _is_plain_loopback(ip_obj):
            raise ValueError(
                f"Non-loopback IP is not permitted in {FAREN_DEV_LOOPBACK_ORIGINS_ENV}: {entry!r}"
            )
        if self_api_port is not None and port == self_api_port:
            raise ValueError(
                f"Dev loopback origin {entry!r} matches FarenAI self API port {self_api_port}"
            )

        canonical = (str(ip_obj), port)
        if canonical in parsed_entries:
            raise ValueError(
                f"Duplicate dev loopback origin in {FAREN_DEV_LOOPBACK_ORIGINS_ENV}: {entry!r}"
            )
        parsed_entries.add(canonical)

    return frozenset(parsed_entries)


def format_dev_loopback_allow(allow: frozenset[tuple[str, int]]) -> list[str]:
    """Format allowlisted loopback ``(ip, port)`` pairs as sorted ``host:port`` strings."""
    return sorted(f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}" for ip, port in allow)


def classify_ip_blocked(ip: IPv4Address | IPv6Address) -> str | None:
    """Return a descriptive block reason if ``ip`` is disallowed by default-deny SSRF rules."""
    if isinstance(ip, IPv6Address):
        if ip.scope_id is not None:
            return "scoped IPv6 address"

        if ip.ipv4_mapped is not None:
            nested_reason = classify_ip_blocked(ip.ipv4_mapped)
            if nested_reason is not None:
                return f"ipv4-mapped IPv6 ({nested_reason})"

        if ip.sixtofour is not None:
            nested_reason = classify_ip_blocked(ip.sixtofour)
            if nested_reason is not None:
                return f"6to4 IPv6 ({nested_reason})"

        if ip.teredo is not None:
            server_ip, client_ip = ip.teredo
            server_reason = classify_ip_blocked(server_ip)
            if server_reason is not None:
                return f"teredo IPv6 server ({server_reason})"
            client_reason = classify_ip_blocked(client_ip)
            if client_reason is not None:
                return f"teredo IPv6 client ({client_reason})"

        if ip in _NAT64_WELL_KNOWN_PREFIX or ip in _NAT64_LOCAL_USE_PREFIX:
            embedded_v4 = IPv4Address(int(ip) & 0xFFFFFFFF)
            nested_reason = classify_ip_blocked(embedded_v4)
            if nested_reason is not None:
                return f"nat64 IPv6 ({nested_reason})"

        if ip.is_site_local:
            return "site-local IPv6 address"
    else:
        if ip in _CGNAT_NETWORK:
            return "carrier-grade NAT (100.64.0.0/10)"

    if ip.is_unspecified:
        return "unspecified address"
    if ip.is_loopback:
        return "loopback address"
    if ip.is_link_local:
        return "link-local address"
    if ip.is_multicast:
        return "multicast address"
    if ip.is_reserved:
        return "reserved address"
    if ip.is_private:
        return "private address"
    if not ip.is_global:
        return "non-global address"
    return None


def _normalize_dns_hostname(url: str, raw_hostname: str) -> str:
    """Normalize a non-IPv6 hostname via IDNA and strip at most one trailing dot."""
    if ":" in raw_hostname or "[" in raw_hostname or "]" in raw_hostname:
        raise SSRFBlockedError(url, f"malformed host {raw_hostname!r}")
    if raw_hostname == "." or raw_hostname.startswith(".") or ".." in raw_hostname:
        raise SSRFBlockedError(url, f"invalid DNS hostname {raw_hostname!r}")

    try:
        ascii_host = raw_hostname.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise SSRFBlockedError(url, f"invalid IDNA hostname {raw_hostname!r}: {exc}") from exc

    if ascii_host == "." or ascii_host.startswith(".") or ".." in ascii_host:
        raise SSRFBlockedError(url, f"invalid DNS hostname {raw_hostname!r}")
    if ascii_host.endswith("."):
        ascii_host = ascii_host[:-1]
    if not ascii_host or len(ascii_host) > 253:
        raise SSRFBlockedError(url, f"invalid DNS hostname length for {raw_hostname!r}")
    if any(ch not in _ALLOWED_DNS_HOST_CHARS for ch in ascii_host):
        raise SSRFBlockedError(url, f"disallowed character in hostname {raw_hostname!r}")
    return ascii_host


async def validate_and_resolve_url(
    url: str,
    *,
    policy: FetchPolicy,
    resolver: DNSResolver,
) -> ResolvedTarget:
    """Validate URL syntax/scheme, resolve host DNS, verify every IP, and return pinned target."""
    if not url or _has_whitespace_or_control(url):
        raise SSRFBlockedError(url, "URL is empty or contains whitespace/control characters")

    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise SSRFBlockedError(url, f"malformed URL: {exc}") from exc

    scheme: Literal["http", "https"]
    if parsed.scheme == "http":
        scheme = "http"
    elif parsed.scheme == "https":
        scheme = "https"
    else:
        raise SSRFBlockedError(url, f"unsupported URL scheme {parsed.scheme!r}")

    if not parsed.netloc:
        raise SSRFBlockedError(url, "missing URL authority/host")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SSRFBlockedError(url, "URL userinfo is not allowed")
    if "\\" in parsed.netloc:
        raise SSRFBlockedError(url, "backslash in URL authority is not allowed")
    if parsed.netloc.endswith(":"):
        raise SSRFBlockedError(url, "empty port in URL authority is not allowed")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError(url, f"invalid URL port: {exc}") from exc

    default_port = 443 if scheme == "https" else 80
    if explicit_port is not None:
        if not (1 <= explicit_port <= 65535):
            raise SSRFBlockedError(url, f"URL port out of range: {explicit_port}")
        port = explicit_port
    else:
        port = default_port

    raw_hostname = parsed.hostname
    if not raw_hostname:
        raise SSRFBlockedError(url, "missing URL host")
    if "%" in raw_hostname:
        raise SSRFBlockedError(url, "percent-encoded or scoped host is not allowed")

    is_ipv6_literal = parsed.netloc.startswith("[")
    literal_ip: IPv4Address | IPv6Address | None
    canonical_host: str

    if is_ipv6_literal:
        try:
            literal_ip = IPv6Address(raw_hostname)
        except ValueError as exc:
            raise SSRFBlockedError(url, f"invalid IPv6 literal {raw_hostname!r}") from exc
        canonical_host = str(literal_ip)
    else:
        ascii_host = _normalize_dns_hostname(url, raw_hostname)
        try:
            literal_ip = IPv4Address(ascii_host)
            canonical_host = str(literal_ip)
        except ValueError:
            literal_ip = None
            canonical_host = ascii_host

    resolved_ips: list[IPv4Address | IPv6Address]
    if literal_ip is not None:
        resolved_ips = [literal_ip]
    else:
        raw_ips = await resolver.resolve(canonical_host, port)
        if not raw_ips:
            raise SSRFBlockedError(
                url,
                f"DNS resolution returned no IP addresses for {canonical_host!r}",
            )
        resolved_ips = []
        for raw_ip in raw_ips:
            try:
                resolved_ips.append(ip_address(raw_ip))
            except ValueError as exc:
                raise SSRFBlockedError(
                    url,
                    f"DNS resolver returned invalid IP address {raw_ip!r}",
                ) from exc

    for ip in resolved_ips:
        block_reason = classify_ip_blocked(ip)
        if block_reason is not None:
            if _is_plain_loopback(ip) and (str(ip), port) in policy.dev_loopback_allow:
                continue
            raise SSRFBlockedError(url, f"resolved IP {ip} is blocked: {block_reason}")

    formatted_host = f"[{canonical_host}]" if is_ipv6_literal else canonical_host
    host_header = formatted_host if port == default_port else f"{formatted_host}:{port}"

    return ResolvedTarget(
        url=url,
        scheme=scheme,
        host=canonical_host,
        port=port,
        pinned_ip=str(resolved_ips[0]),
        host_header=host_header,
    )


__all__ = [
    "DNSResolver",
    "FAREN_DEV_LOOPBACK_ORIGINS_ENV",
    "FetchPolicy",
    "ResolvedTarget",
    "SSRFBlockedError",
    "SystemDNSResolver",
    "classify_ip_blocked",
    "format_dev_loopback_allow",
    "parse_dev_loopback_origins",
    "validate_and_resolve_url",
]
