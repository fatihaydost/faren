"""Unit tests for default-deny SSRF validator, IP classifier, and DNS resolver."""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path

import pytest

from faren.fetch import (
    FAREN_DEV_LOOPBACK_ORIGINS_ENV,
    DNSResolver,
    FetchPolicy,
    ResolvedTarget,
    SSRFBlockedError,
    SystemDNSResolver,
    classify_ip_blocked,
    format_dev_loopback_allow,
    parse_dev_loopback_origins,
    validate_and_resolve_url,
)


class _StaticResolver:
    """Deterministic fake DNS resolver returning a fixed IP list."""

    def __init__(self, ips: list[str]) -> None:
        self._ips = list(ips)
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        return list(self._ips)


class _SequencedResolver:
    """Fake DNS resolver returning successive IP lists to simulate DNS rebinding."""

    def __init__(self, responses: list[list[str]]) -> None:
        self._responses = [list(item) for item in responses]
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return list(self._responses[idx])


class _FailingResolver:
    """Fake DNS resolver raising socket.gaierror."""

    async def resolve(self, host: str, port: int) -> list[str]:
        raise socket.gaierror(socket.EAI_NONAME, f"Name or service not known: {host}:{port}")


@pytest.mark.parametrize(
    ("bad_url", "resolved_ips"),
    [
        ("http://0.0.0.0/", ["0.0.0.0"]),
        ("http://127.0.0.1:8765/", ["127.0.0.1"]),
        ("http://127.1/", ["127.0.0.1"]),
        ("http://0177.0.0.1/", ["127.0.0.1"]),
        ("http://2130706433/", ["127.0.0.1"]),
        ("http://0x7f.0.0.1/", ["127.0.0.1"]),
        ("http://localhost./", ["127.0.0.1"]),
        ("http://10.0.0.1/", ["10.0.0.1"]),
        ("http://172.16.0.1/", ["172.16.0.1"]),
        ("http://192.168.1.1/", ["192.168.1.1"]),
        ("http://169.254.169.254/latest/meta-data/", ["169.254.169.254"]),
        ("http://100.64.0.1/", ["100.64.0.1"]),
        ("http://[::1]:8765/", ["::1"]),
        ("http://[fd00::1]/", ["fd00::1"]),
        ("http://[fe80::1]/", ["fe80::1"]),
        ("http://[::ffff:169.254.169.254]/", ["::ffff:169.254.169.254"]),
        ("http://[::ffff:127.0.0.1]/", ["::ffff:127.0.0.1"]),
        ("http://[2002:7f00:0001::]/", ["2002:7f00:0001::"]),
        (
            "http://[2001:0000:4136:e378:8000:63bf:3fff:fdd2]/",
            ["2001:0000:4136:e378:8000:63bf:3fff:fdd2"],
        ),
        ("http://[64:ff9b::169.254.169.254]/", ["64:ff9b::169.254.169.254"]),
        ("file:///etc/passwd", []),
        ("gopher://127.0.0.1:70/", []),
        # Additional non-global, embedded-IPv4, multicast, reserved, and transition ranges
        ("http://[64:ff9b:1::10.0.0.1]/", ["64:ff9b:1::10.0.0.1"]),
        ("http://[64:ff9b::93.184.216.34]/", ["64:ff9b::93.184.216.34"]),
        ("http://[::ffff:100.64.0.1]/", ["::ffff:100.64.0.1"]),
        ("http://[2002:5db8:d822::]/", ["2002:5db8:d822::"]),
        ("http://[2001:0000:0a00:0001:8000:63bf:a247:27dd]/", []),
        ("http://[::169.254.169.254]/", ["::169.254.169.254"]),
        ("http://[::ffff:0:169.254.169.254]/", ["::ffff:0:169.254.169.254"]),
        ("http://[fec0::1]/", ["fec0::1"]),
        ("http://[::]/", ["::"]),
        ("http://224.0.0.1/", ["224.0.0.1"]),
        ("http://239.255.255.250/", ["239.255.255.250"]),
        ("http://[ff02::1]/", ["ff02::1"]),
        ("http://[ff0e::1]/", ["ff0e::1"]),
        ("http://240.0.0.1/", ["240.0.0.1"]),
        ("http://255.255.255.255/", ["255.255.255.255"]),
        ("http://192.0.2.1/", ["192.0.2.1"]),
        ("http://198.18.0.1/", ["198.18.0.1"]),
        ("http://[2001:db8::1]/", ["2001:db8::1"]),
        ("http://127\u30020\u30020\u30021/", ["127.0.0.1"]),
    ],
)
async def test_ssrf_default_deny_blocks_all_non_global_and_embedded_ipv4(
    bad_url: str,
    resolved_ips: list[str],
) -> None:
    """Default-deny FetchPolicy rejects all non-global, embedded-IPv4, and non-HTTP URLs."""
    policy = FetchPolicy()
    resolver = _StaticResolver(resolved_ips)

    with pytest.raises(SSRFBlockedError) as exc_info:
        await validate_and_resolve_url(bad_url, policy=policy, resolver=resolver)

    assert exc_info.value.url == bad_url
    assert exc_info.value.reason


@pytest.mark.parametrize(
    "malformed_url",
    [
        "",
        "   ",
        "ftp://example.com/file.txt",
        "data:text/html,<h1>hi</h1>",
        "javascript:alert(1)",
        "ws://example.com/socket",
        "/relative/path",
        "//127.0.0.1/path",
        "http:///missing-host",
        "http://./",
        "http://../",
        "http://example.com../",
        "http://.example.com/",
        "http://foo..bar/",
        "http://user:pass@example.com/",
        "http://user@example.com/",
        "http://@example.com/",
        "http://example.com\\@127.0.0.1/",
        "http://127.0.0.1\\@example.com/",
        "http://example.com:0/",
        "http://example.com:65536/",
        "http://example.com:/",
        "http://[::1/",
        "http://[fe80::1%eth0]/",
        "http://[fe80::1%25eth0]/",
        "http://example.com/\r\nX-Injected: 1",
        "http://example.com/\x00",
        " https://example.com/",
        "https://example.com/ ",
        "https://example.com/path with space",
    ],
)
async def test_ssrf_rejects_malformed_urls_userinfo_control_chars_and_bad_ports(
    malformed_url: str,
) -> None:
    """URL validation rejects malformed syntax, userinfo, control chars, and invalid ports."""
    policy = FetchPolicy()
    resolver = _StaticResolver(["93.184.216.34"])

    with pytest.raises(SSRFBlockedError) as exc_info:
        await validate_and_resolve_url(malformed_url, policy=policy, resolver=resolver)

    assert exc_info.value.url == malformed_url
    assert exc_info.value.reason
    assert resolver.calls == []


async def test_ssrf_blocks_empty_and_invalid_resolver_results() -> None:
    """Empty DNS responses and non-IP strings from a resolver fail closed."""
    policy = FetchPolicy()

    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "https://example.com/",
            policy=policy,
            resolver=_StaticResolver([]),
        )

    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "https://example.com/",
            policy=policy,
            resolver=_StaticResolver(["not-an-ip"]),
        )


async def test_ssrf_propagates_dns_oserror() -> None:
    """System DNS resolution failures (OSError/gaierror) propagate for network_error handling."""
    policy = FetchPolicy()
    with pytest.raises(socket.gaierror):
        await validate_and_resolve_url(
            "https://nonexistent.invalid/",
            policy=policy,
            resolver=_FailingResolver(),
        )


async def test_ssrf_blocks_dns_rebinding_and_trailing_dot_normalizes_for_public_host() -> None:
    """Mixed public+private DNS and DNS rebinding are blocked; trailing dot is normalized."""
    policy = FetchPolicy()

    # Mixed public + private IP list must always be rejected.
    mixed_resolver = _StaticResolver(["93.184.216.34", "10.0.0.1"])
    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "https://example.com/news",
            policy=policy,
            resolver=mixed_resolver,
        )

    # DNS rebinding: call 1 returns public IP, call 2 rebinds to private IP -> call 2 blocked.
    rebinding_resolver = _SequencedResolver([["93.184.216.34"], ["10.0.0.1"]])
    first = await validate_and_resolve_url(
        "https://rebind.example.com/news",
        policy=policy,
        resolver=rebinding_resolver,
    )
    assert first == ResolvedTarget(
        url="https://rebind.example.com/news",
        scheme="https",
        host="rebind.example.com",
        port=443,
        pinned_ip="93.184.216.34",
        host_header="rebind.example.com",
    )

    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "https://rebind.example.com/news",
            policy=policy,
            resolver=rebinding_resolver,
        )
    assert len(rebinding_resolver.calls) == 2

    # Trailing dot on public DNS host strips single trailing dot for host/SNI and Host header.
    public_resolver = _StaticResolver(["93.184.216.34"])
    normalized = await validate_and_resolve_url(
        "https://example.com./news",
        policy=policy,
        resolver=public_resolver,
    )
    assert normalized == ResolvedTarget(
        url="https://example.com./news",
        scheme="https",
        host="example.com",
        port=443,
        pinned_ip="93.184.216.34",
        host_header="example.com",
    )
    assert public_resolver.calls == [("example.com", 443)]

    # Non-default port + uppercase + trailing dot.
    custom_port = await validate_and_resolve_url(
        "HTTPS://EXAMPLE.COM.:8443/feed?page=2",
        policy=policy,
        resolver=_StaticResolver(["93.184.216.34"]),
    )
    assert custom_port.scheme == "https"
    assert custom_port.host == "example.com"
    assert custom_port.port == 8443
    assert custom_port.host_header == "example.com:8443"
    assert custom_port.pinned_ip == "93.184.216.34"


async def test_ssrf_allows_public_ipv4_ipv6_literals_and_idn_host() -> None:
    """Public IPv4/IPv6 literals and IDN domains resolve cleanly without unnecessary DNS calls."""
    policy = FetchPolicy()
    unused_resolver = _StaticResolver([])

    v4 = await validate_and_resolve_url(
        "http://93.184.216.34:80/index.html",
        policy=policy,
        resolver=unused_resolver,
    )
    assert v4 == ResolvedTarget(
        url="http://93.184.216.34:80/index.html",
        scheme="http",
        host="93.184.216.34",
        port=80,
        pinned_ip="93.184.216.34",
        host_header="93.184.216.34",
    )
    assert unused_resolver.calls == []

    v6 = await validate_and_resolve_url(
        "https://[2606:2800:220:1:248:1893:25c8:1946]:8443/",
        policy=policy,
        resolver=unused_resolver,
    )
    assert v6 == ResolvedTarget(
        url="https://[2606:2800:220:1:248:1893:25c8:1946]:8443/",
        scheme="https",
        host="2606:2800:220:1:248:1893:25c8:1946",
        port=8443,
        pinned_ip="2606:2800:220:1:248:1893:25c8:1946",
        host_header="[2606:2800:220:1:248:1893:25c8:1946]:8443",
    )

    v6_default = await validate_and_resolve_url(
        "http://[2606:2800:220:1:248:1893:25c8:1946]/",
        policy=policy,
        resolver=unused_resolver,
    )
    assert v6_default.host_header == "[2606:2800:220:1:248:1893:25c8:1946]"

    idn_resolver = _StaticResolver(["93.184.216.34"])
    idn = await validate_and_resolve_url(
        "https://m\u00fcnchen.de/",
        policy=policy,
        resolver=idn_resolver,
    )
    assert idn.host == "xn--mnchen-3ya.de"
    assert idn.host_header == "xn--mnchen-3ya.de"
    assert idn_resolver.calls == [("xn--mnchen-3ya.de", 443)]


def test_classify_ip_blocked_public_vs_blocked_reasons() -> None:
    """classify_ip_blocked allows global unicast IPs and returns descriptive block reasons."""
    assert classify_ip_blocked(IPv4Address("93.184.216.34")) is None
    assert classify_ip_blocked(IPv4Address("1.1.1.1")) is None
    assert classify_ip_blocked(IPv6Address("2606:2800:220:1:248:1893:25c8:1946")) is None
    assert classify_ip_blocked(IPv6Address("2001:4860:4860::8888")) is None
    assert classify_ip_blocked(IPv6Address("::ffff:93.184.216.34")) is None

    assert classify_ip_blocked(IPv4Address("100.64.0.1")) is not None
    assert classify_ip_blocked(IPv4Address("100.127.255.254")) is not None
    assert classify_ip_blocked(IPv4Address("224.0.0.1")) is not None
    assert classify_ip_blocked(IPv6Address("ff02::1")) is not None
    assert classify_ip_blocked(IPv6Address("fec0::1")) is not None
    assert classify_ip_blocked(IPv6Address("2001:4860:4860::8888%eth0")) is not None

    mapped_reason = classify_ip_blocked(IPv6Address("::ffff:169.254.169.254"))
    assert mapped_reason is not None and "ipv4-mapped" in mapped_reason

    sixtofour_reason = classify_ip_blocked(IPv6Address("2002:7f00:0001::"))
    assert sixtofour_reason is not None and "6to4" in sixtofour_reason

    teredo_client_reason = classify_ip_blocked(
        IPv6Address("2001:0000:4136:e378:8000:63bf:3fff:fdd2")
    )
    assert teredo_client_reason is not None and "teredo" in teredo_client_reason

    teredo_server_reason = classify_ip_blocked(
        IPv6Address("2001:0000:0a00:0001:8000:63bf:a247:27dd")
    )
    assert teredo_server_reason is not None and "teredo" in teredo_server_reason

    nat64_wk_reason = classify_ip_blocked(IPv6Address("64:ff9b::169.254.169.254"))
    assert nat64_wk_reason is not None and "nat64" in nat64_wk_reason

    nat64_local_reason = classify_ip_blocked(IPv6Address("64:ff9b:1::10.0.0.1"))
    assert nat64_local_reason is not None and "nat64" in nat64_local_reason


def test_parse_dev_loopback_origins_strict_literal_ip_port_and_self_port_rejection() -> None:
    """FAREN_DEV_LOOPBACK_ORIGINS parser allows only exact literal loopback ip:port pairs."""
    assert FAREN_DEV_LOOPBACK_ORIGINS_ENV == "FAREN_DEV_LOOPBACK_ORIGINS"
    assert parse_dev_loopback_origins(None) == frozenset()
    assert parse_dev_loopback_origins("") == frozenset()
    assert parse_dev_loopback_origins("   ") == frozenset()

    parsed = parse_dev_loopback_origins("127.0.0.1:8765,[::1]:8766", self_api_port=8000)
    assert parsed == frozenset({("127.0.0.1", 8765), ("::1", 8766)})
    assert format_dev_loopback_allow(parsed) == ["127.0.0.1:8765", "[::1]:8766"]

    # Canonicalizes expanded IPv6 loopback and trims comma-adjacent spaces.
    canonical = parse_dev_loopback_origins(" 127.0.0.1:8765 , [0:0:0:0:0:0:0:1]:8766 ")
    assert canonical == frozenset({("127.0.0.1", 8765), ("::1", 8766)})

    invalid_inputs = [
        "localhost:8765",
        "127.0.0.1",
        "127.0.0.1:*",
        "127.0.0.1:0",
        "127.0.0.1:65536",
        "127.0.0.1:-1",
        "127.0.0.1:08765",
        "127.0.0.1:8765/path",
        "http://127.0.0.1:8765",
        "93.184.216.34:80",
        "10.0.0.1:8765",
        "169.254.169.254:80",
        "::1:8766",
        "[::1]",
        "[127.0.0.1]:8765",
        "[::ffff:127.0.0.1]:8765",
        "[::1%lo]:8766",
        "127.1:8765",
        "127.0.0.1:8765,",
        ",127.0.0.1:8765",
        "127.0.0.1:8765,,[::1]:8766",
        "127.0.0.1:8765,127.0.0.1:8765",
        "[::1]:8766,[0:0:0:0:0:0:0:1]:8766",
        "127.0.0.1 :8765",
        "127.0.0.1: 8765",
        "127.0.0.1:8765\n",
    ]
    for raw in invalid_inputs:
        with pytest.raises(ValueError, match=r".+"):
            parse_dev_loopback_origins(raw, self_api_port=8000)

    # Rejects self API bind port for both IPv4 and IPv6 loopback.
    with pytest.raises(ValueError, match="self"):
        parse_dev_loopback_origins("127.0.0.1:8000", self_api_port=8000)
    with pytest.raises(ValueError, match="self"):
        parse_dev_loopback_origins("[::1]:8000", self_api_port=8000)

    # Rejects invalid self_api_port values.
    with pytest.raises(ValueError):
        parse_dev_loopback_origins("127.0.0.1:8765", self_api_port=0)
    with pytest.raises(ValueError):
        parse_dev_loopback_origins("127.0.0.1:8765", self_api_port=True)


async def test_dev_loopback_allow_exact_ip_port_only() -> None:
    """dev_loopback_allow permits exact resolved (loopback_ip, port) and rejects all else."""
    policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 8765)}))
    unused_resolver = _StaticResolver([])

    # Exact literal IPv4 loopback + port is allowed.
    literal_target = await validate_and_resolve_url(
        "http://127.0.0.1:8765/items",
        policy=policy,
        resolver=unused_resolver,
    )
    assert literal_target == ResolvedTarget(
        url="http://127.0.0.1:8765/items",
        scheme="http",
        host="127.0.0.1",
        port=8765,
        pinned_ip="127.0.0.1",
        host_header="127.0.0.1:8765",
    )

    # Hostname resolving solely to allowlisted (127.0.0.1, 8765) is allowed (e.g. TLS SNI test).
    sni_resolver = _StaticResolver(["127.0.0.1"])
    sni_target = await validate_and_resolve_url(
        "https://fixture.example.test:8765/ok",
        policy=policy,
        resolver=sni_resolver,
    )
    assert sni_target == ResolvedTarget(
        url="https://fixture.example.test:8765/ok",
        scheme="https",
        host="fixture.example.test",
        port=8765,
        pinned_ip="127.0.0.1",
        host_header="fixture.example.test:8765",
    )

    # Wrong port on 127.0.0.1 -> blocked.
    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "http://127.0.0.1:8766/items",
            policy=policy,
            resolver=unused_resolver,
        )

    # Different loopback IP (::1) on allowed port -> blocked.
    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "http://[::1]:8765/items",
            policy=policy,
            resolver=unused_resolver,
        )

    # IPv4-mapped loopback on allowed port -> blocked.
    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "http://[::ffff:127.0.0.1]:8765/items",
            policy=policy,
            resolver=unused_resolver,
        )

    # Mixed [127.0.0.1, ::1] -> blocked because ::1 is not allowlisted.
    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "http://localhost:8765/items",
            policy=policy,
            resolver=_StaticResolver(["127.0.0.1", "::1"]),
        )

    # Mixed [127.0.0.1, 169.254.169.254] -> blocked because metadata IP is not loopback.
    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "http://fixture.example.test:8765/items",
            policy=policy,
            resolver=_StaticResolver(["127.0.0.1", "169.254.169.254"]),
        )

    # Exact IPv6 loopback allowlist works and brackets Host header.
    v6_policy = FetchPolicy(dev_loopback_allow=frozenset({("::1", 8766)}))
    v6_target = await validate_and_resolve_url(
        "http://[0:0:0:0:0:0:0:1]:8766/items",
        policy=v6_policy,
        resolver=unused_resolver,
    )
    assert v6_target == ResolvedTarget(
        url="http://[0:0:0:0:0:0:0:1]:8766/items",
        scheme="http",
        host="::1",
        port=8766,
        pinned_ip="::1",
        host_header="[::1]:8766",
    )

    # Scoped IPv6 loopback returned by a resolver is still blocked even when ::1 is allowlisted.
    with pytest.raises(SSRFBlockedError):
        await validate_and_resolve_url(
            "http://fixture.example.test:8766/items",
            policy=v6_policy,
            resolver=_StaticResolver(["::1%lo"]),
        )


def test_fetch_policy_defaults_immutability_and_validation() -> None:
    """FetchPolicy is frozen, defaults match spec, and invalid configs are rejected."""
    policy = FetchPolicy()
    assert policy.dev_loopback_allow == frozenset()
    assert policy.max_redirects == 5
    assert policy.max_response_bytes == 10_485_760
    assert policy.connect_timeout_s == 5.0
    assert policy.read_timeout_s == 15.0
    assert policy.total_doc_timeout_s == 30.0
    assert format_dev_loopback_allow(policy.dev_loopback_allow) == []

    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.max_redirects = 10  # type: ignore[misc]

    # Defense-in-depth validation on direct FetchPolicy construction.
    with pytest.raises(ValueError):
        FetchPolicy(dev_loopback_allow=frozenset({("10.0.0.1", 8765)}))
    with pytest.raises(ValueError):
        FetchPolicy(dev_loopback_allow=frozenset({("localhost", 8765)}))
    with pytest.raises(ValueError):
        FetchPolicy(dev_loopback_allow=frozenset({("::ffff:127.0.0.1", 8765)}))
    with pytest.raises(ValueError):
        FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 0)}))
    with pytest.raises(ValueError):
        FetchPolicy(max_redirects=-1)
    with pytest.raises(ValueError):
        FetchPolicy(max_response_bytes=0)
    with pytest.raises(ValueError):
        FetchPolicy(total_doc_timeout_s=0.0)
    with pytest.raises(ValueError):
        FetchPolicy(connect_timeout_s=float("nan"))
    with pytest.raises(ValueError):
        FetchPolicy(read_timeout_s=float("inf"))
    with pytest.raises(ValueError):
        FetchPolicy(max_redirects=True)
    with pytest.raises(ValueError):
        FetchPolicy(dev_loopback_allow={("127.0.0.1", 8765)})  # type: ignore[arg-type]


async def test_system_dns_resolver_deduplicates_preserving_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SystemDNSResolver delegates to loop.getaddrinfo and deduplicates IPs in order."""
    loop = asyncio.get_running_loop()
    recorded: list[tuple[str, int, int, int]] = []

    async def fake_getaddrinfo(
        host: str,
        port: int,
        *,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[tuple[int, int, int, str, tuple[object, ...]]]:
        recorded.append((host, port, family, type))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2606:2800:220:1:248:1893:25c8:1946", port, 0, 0),
            ),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    resolver: DNSResolver = SystemDNSResolver()
    ips = await resolver.resolve("example.com", 443)

    assert ips == ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]
    assert recorded == [("example.com", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)]
    assert all(ip_address(ip) for ip in ips)


def test_fetch_ssrf_module_has_no_forbidden_imports() -> None:
    """Pure L1 SSRF modules never import faren.api, openai, anthropic, or httpx."""
    fetch_dir = Path(__file__).resolve().parent.parent / "faren" / "fetch"
    forbidden_roots = {"openai", "anthropic", "httpx"}

    for filename in ("__init__.py", "ssrf.py"):
        source = (fetch_dir / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_roots
                    assert not alias.name.startswith("faren.api")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_roots
                assert not node.module.startswith("faren.api")
