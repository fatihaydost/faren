"""Tests for M5 T2: Fernet master key, encrypted secrets, Tier 1 injection, redaction & repos."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

from faren.fetch.http_fetcher import FetchError, Tier1HttpFetcher
from faren.fetch.ssrf import FetchPolicy
from faren.ids import new_ulid
from faren.llm.redaction import (
    REDACTED_TOKEN,
    SecretRedactionRegistry,
    install_log_record_redaction,
    redact_secrets,
)
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sources.models import BuiltinExtractorRef, FetchPlan, SourceSpec
from faren.storage.db import Database, open_connection, run_migrations
from faren.storage.repositories import (
    AUDIT_LOG_DETAIL_MAX_BYTES,
    RUN_EVENT_PAYLOAD_MAX_BYTES,
    AppSettingsRepository,
    AuditLogRepository,
    InvalidCursorError,
    RadarRepository,
    RadarRow,
    RunEventRepository,
    RunRepository,
    RunRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.storage.secrets import (
    FAREN_MASTER_KEY_ENV,
    FAREN_MASTER_KEY_PATH_ENV,
    DatabaseSecretResolver,
    SecretAlreadyExistsError,
    SecretDecryptionError,
    SecretInUseError,
    SecretKeyError,
    SecretNotFoundError,
    SecretStore,
    SecretValidationError,
    extract_allowed_loopback_ips,
    load_or_create_master_key,
    normalize_allowed_domain,
    validate_secret_header_bindings_for_plan,
)


class _StaticDNSResolver:
    def __init__(self, mapping: dict[str, list[str]]) -> None:
        self._mapping = mapping

    async def resolve(self, host: str, port: int) -> list[str]:
        return list(self._mapping.get(host, ["93.184.216.34"]))


@dataclass(frozen=True)
class _FakeSecret:
    name: str
    kind: str
    allowed_domains: frozenset[str]
    value: str = field(repr=False)


class _InMemorySecretResolver:
    def __init__(self, items: dict[str, _FakeSecret]) -> None:
        self._items = items

    async def resolve(self, name: str) -> _FakeSecret | None:
        return self._items.get(name)


def _make_schema() -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True),
            FieldDef(name="title", type="str", required=True),
        ]
    )


def _seed_source_with_spec(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    seed_url: str,
    secret_header_refs: dict[str, str] | None = None,
    version: int = 1,
) -> SourceSpec:
    now = datetime(2026, 4, 15, 12, 0, 0, tzinfo=UTC)
    SourceRepository.insert(
        conn,
        SourceRow(
            source_id=source_id,
            name=f"Source {source_id}",
            seed_url=seed_url,
            active_spec_version=version,
            graduation_state="scripted",
            health_state="healthy",
            created_at=now,
            updated_at=now,
        ),
    )
    spec = SourceSpec(
        version=version,
        fetch_plan=FetchPlan(
            seed_urls=[seed_url],
            tier="static_http",
            secret_header_refs=secret_header_refs or {},
        ),
        record_schema=_make_schema(),
        record_key=["id"],
        expectations=Expectations(min_records=1),
        extractor=BuiltinExtractorRef(builtin_id="demo_announcements"),
        author="explore",
        summary="Initial spec",
    )
    SourceSpecRepository.insert(conn, source_id, spec, created_at=now)
    return spec


# ---------------------------------------------------------------------------
# S1 / C4: Master key precedence, atomic 0600 creation & fail-closed checks
# ---------------------------------------------------------------------------


def test_master_key_precedence_and_atomic_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. :memory: DB with no overrides creates ephemeral key and touches zero files.
    default_key_path = tmp_path / "default_unused" / "master.key"
    import faren.storage.secrets as secrets_mod

    monkeypatch.setattr(secrets_mod, "DEFAULT_MASTER_KEY_PATH", default_key_path)
    mem_key_1 = load_or_create_master_key(is_memory_db=True)
    mem_key_2 = load_or_create_master_key(is_memory_db=True)
    assert mem_key_1 != mem_key_2
    assert not default_key_path.exists()
    assert not default_key_path.parent.exists()

    # 2. On-disk default creates parent 0o700 and file 0o600, then reloads identically.
    disk_key = load_or_create_master_key(is_memory_db=False)
    assert default_key_path.exists()
    assert stat.S_IMODE(default_key_path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(default_key_path.stat().st_mode) == 0o600
    assert load_or_create_master_key(is_memory_db=False) == disk_key

    # 3. FAREN_MASTER_KEY_PATH overrides DEFAULT_MASTER_KEY_PATH.
    env_path = tmp_path / "env_dir" / "custom.key"
    monkeypatch.setenv(FAREN_MASTER_KEY_PATH_ENV, str(env_path))
    env_path_key = load_or_create_master_key(is_memory_db=False)
    assert env_path.exists()
    assert env_path_key != disk_key

    # 4. FAREN_MASTER_KEY overrides FAREN_MASTER_KEY_PATH.
    explicit_env_key = Fernet.generate_key()
    monkeypatch.setenv(FAREN_MASTER_KEY_ENV, explicit_env_key.decode("ascii"))
    assert load_or_create_master_key(is_memory_db=False) == explicit_env_key

    # 5. Explicit master_key_path overrides FAREN_MASTER_KEY.
    arg_key_path = tmp_path / "arg_dir" / "arg.key"
    arg_key = load_or_create_master_key(master_key_path=arg_key_path, is_memory_db=True)
    assert arg_key_path.exists()
    assert arg_key != explicit_env_key


def test_master_key_fail_closed_on_loose_perms_corrupt_empty_and_symlink(tmp_path: Path) -> None:
    # Loose permissions (0o644) -> rejected.
    loose_file = tmp_path / "loose.key"
    loose_file.write_bytes(Fernet.generate_key() + b"\n")
    os.chmod(loose_file, 0o644)
    with pytest.raises(SecretKeyError, match="unsafe permissions"):
        load_or_create_master_key(master_key_path=loose_file)

    # Group-readable (0o640) -> rejected.
    os.chmod(loose_file, 0o640)
    with pytest.raises(SecretKeyError, match="unsafe permissions"):
        load_or_create_master_key(master_key_path=loose_file)

    # Corrupt file (0o600) -> rejected, NOT silently regenerated!
    corrupt_file = tmp_path / "corrupt.key"
    corrupt_file.write_bytes(b"not-a-valid-fernet-key\n")
    os.chmod(corrupt_file, 0o600)
    with pytest.raises(SecretKeyError, match="not a valid Fernet key"):
        load_or_create_master_key(master_key_path=corrupt_file)
    assert corrupt_file.read_bytes() == b"not-a-valid-fernet-key\n"

    # Empty file (0o600) -> rejected, NOT silently regenerated!
    empty_file = tmp_path / "empty.key"
    empty_file.write_bytes(b"")
    os.chmod(empty_file, 0o600)
    with pytest.raises(SecretKeyError, match="empty"):
        load_or_create_master_key(master_key_path=empty_file)
    assert empty_file.read_bytes() == b""

    # Broken symlink -> rejected.
    broken_link = tmp_path / "broken.key"
    broken_link.symlink_to(tmp_path / "missing-target.key")
    with pytest.raises(SecretKeyError, match="broken symlink"):
        load_or_create_master_key(master_key_path=broken_link)

    # Symlink to a valid 0o600 regular file owned by current UID -> accepted.
    real_target = tmp_path / "real-target.key"
    expected_key = Fernet.generate_key()
    real_target.write_bytes(expected_key + b"\n")
    os.chmod(real_target, 0o600)
    valid_link = tmp_path / "linked.key"
    valid_link.symlink_to(real_target)
    assert load_or_create_master_key(master_key_path=valid_link) == expected_key


# ---------------------------------------------------------------------------
# S2 / C2: SecretStore CRUD, domain rules & transactional PUT/DELETE integrity
# ---------------------------------------------------------------------------


def test_secret_domain_validation_and_loopback_exception() -> None:
    assert normalize_allowed_domain("Portal.Example.COM.") == "portal.example.com"
    assert normalize_allowed_domain("münchen.example") == "xn--mnchen-3ya.example"

    # Wildcards, ports, schemes, paths, numeric shorthands, arbitrary IPs rejected.
    for bad in (
        "*.example.com",
        "example.com:443",
        "https://example.com",
        "example.com/path",
        "user@example.com",
        "127.1",
        "93.184.216.34",
        "10.0.0.1",
        "127.0.0.1",
        "::1",
        "localhost",
        "",
    ):
        with pytest.raises(SecretValidationError):
            normalize_allowed_domain(bad)

    # Loopback literal allowed ONLY when configured in dev_loopback_allow.
    policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 8765), ("::1", 8766)}))
    allowed_ips = extract_allowed_loopback_ips(policy)
    assert normalize_allowed_domain("127.0.0.1", allowed_loopback_ips=allowed_ips) == "127.0.0.1"
    assert normalize_allowed_domain("::1", allowed_loopback_ips=allowed_ips) == "::1"
    with pytest.raises(SecretValidationError):
        normalize_allowed_domain("127.0.0.1:8765", allowed_loopback_ips=allowed_ips)
    with pytest.raises(SecretValidationError):
        normalize_allowed_domain("127.0.0.2", allowed_loopback_ips=allowed_ips)


def test_secret_store_encryption_and_transactional_reference_integrity(tmp_path: Path) -> None:
    conn = open_connection(tmp_path / "secrets.db")
    try:
        run_migrations(conn)
        key = Fernet.generate_key()
        store = SecretStore(key)
        plaintext_token = "Bearer ultra-secret-token-xyz-98765"

        meta = store.create(
            conn,
            name="portal_auth",
            kind="header",
            value=plaintext_token,
            allowed_domains=["Portal.Example.COM", "api.example.com"],
        )
        assert meta.name == "portal_auth"
        assert meta.allowed_domains == ("api.example.com", "portal.example.com")
        assert plaintext_token not in repr(meta)
        assert plaintext_token not in meta.model_dump_json()

        # Raw SQLite row stores ciphertext only, never plaintext.
        raw_row = conn.execute(
            "SELECT ciphertext FROM secrets WHERE name = ?",
            ("portal_auth",),
        ).fetchone()
        assert raw_row is not None
        assert plaintext_token not in str(raw_row["ciphertext"])

        # Wrong master key fails closed with SecretDecryptionError.
        wrong_store = SecretStore(Fernet.generate_key())
        with pytest.raises(SecretDecryptionError):
            wrong_store.resolve_secret(conn, name="portal_auth")

        # Resolved secret hides plaintext from repr().
        resolved = store.resolve_secret(conn, name="portal_auth")
        assert resolved is not None
        assert resolved.value == plaintext_token
        assert plaintext_token not in repr(resolved)

        # Duplicate name rejected.
        with pytest.raises(SecretAlreadyExistsError):
            store.create(
                conn,
                name="portal_auth",
                kind="header",
                value="other",
                allowed_domains=["portal.example.com"],
            )

        # Validation rejects CR/LF/NUL values and invalid names.
        with pytest.raises(SecretValidationError):
            store.create(
                conn,
                name="bad_val",
                kind="header",
                value="abc\r\nX-Injected: evil",
                allowed_domains=["portal.example.com"],
            )
        with pytest.raises(SecretValidationError):
            store.create(
                conn,
                name="../bad",
                kind="header",
                value="abc",
                allowed_domains=["portal.example.com"],
            )

        # Attach an active source referencing portal_auth on portal.example.com.
        _seed_source_with_spec(
            conn,
            source_id="src_portal",
            seed_url="https://portal.example.com/announcements",
            secret_header_refs={"Authorization": "portal_auth"},
        )

        listed = store.list_metadata(conn)
        assert len(listed) == 1
        assert listed[0].referenced_by_source_ids == ("src_portal",)

        # DELETE blocked with SecretInUseError (409).
        with pytest.raises(SecretInUseError) as exc_del:
            store.delete(conn, name="portal_auth")
        assert exc_del.value.referencing_source_ids == ("src_portal",)

        # PUT narrowing allowed_domains so portal.example.com is dropped -> blocked (409).
        with pytest.raises(SecretInUseError) as exc_narrow:
            store.update(
                conn,
                name="portal_auth",
                allowed_domains=["api.example.com"],
            )
        assert exc_narrow.value.referencing_source_ids == ("src_portal",)

        # PUT switching kind header -> cookie while bound to Authorization -> blocked (409).
        with pytest.raises(SecretInUseError) as exc_kind:
            store.update(conn, name="portal_auth", kind="cookie")
        assert exc_kind.value.referencing_source_ids == ("src_portal",)

        # PUT rotating value and keeping portal.example.com -> succeeds!
        updated_meta, rotated = store.update(
            conn,
            name="portal_auth",
            value="Bearer rotated-token-54321",
            allowed_domains=["portal.example.com", "extra.example.com"],
        )
        assert rotated == "Bearer rotated-token-54321"
        assert updated_meta.allowed_domains == ("extra.example.com", "portal.example.com")
        assert updated_meta.referenced_by_source_ids == ("src_portal",)
        resolved_after = store.resolve_secret(conn, name="portal_auth")
        assert resolved_after is not None
        assert resolved_after.value == "Bearer rotated-token-54321"

        # Plan binding validation checks HTTPS, host match, and kind match.
        policy = FetchPolicy()
        ok_plan = FetchPlan(
            seed_urls=["https://portal.example.com/list"],
            secret_header_refs={"Authorization": "portal_auth"},
        )
        assert validate_secret_header_bindings_for_plan(conn, ok_plan, policy=policy) == []

        http_plan = FetchPlan(
            seed_urls=["http://portal.example.com/list"],
            secret_header_refs={"Authorization": "portal_auth"},
        )
        http_errs = validate_secret_header_bindings_for_plan(conn, http_plan, policy=policy)
        assert any("https://" in err for err in http_errs)

        wrong_host_plan = FetchPlan(
            seed_urls=["https://other.example.com/list"],
            secret_header_refs={"Authorization": "portal_auth"},
        )
        host_errs = validate_secret_header_bindings_for_plan(conn, wrong_host_plan, policy=policy)
        assert any("not authorized" in err for err in host_errs)

        # Delete source -> DELETE secret now succeeds; missing secret -> SecretNotFoundError.
        conn.execute("DELETE FROM sources WHERE source_id = 'src_portal'")
        deleted = store.delete(conn, name="portal_auth")
        assert deleted.name == "portal_auth"
        with pytest.raises(SecretNotFoundError):
            store.delete(conn, name="portal_auth")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# S3 / C2 / C3 / r2: Tier 1 HTTP injection, fail-closed hop-0 & redirect strip
# ---------------------------------------------------------------------------


def test_tier1_hop0_injection_and_fail_closed_cases() -> None:
    secret_val = "Bearer hop0-super-secret-value-123"
    cookie_val = "sessionid=cookie-secret-abc-999"
    resolver = _InMemorySecretResolver(
        {
            "api_token": _FakeSecret(
                name="api_token",
                kind="header",
                allowed_domains=frozenset({"portal.example.com", "127.0.0.1"}),
                value=secret_val,
            ),
            "portal_cookie": _FakeSecret(
                name="portal_cookie",
                kind="cookie",
                allowed_domains=frozenset({"portal.example.com"}),
                value=cookie_val,
            ),
        }
    )

    seen_requests: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((str(request.url), dict(request.headers)))
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})

    dns = _StaticDNSResolver({"portal.example.com": ["93.184.216.34"]})
    policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 8765)}))
    fetcher = Tier1HttpFetcher(
        policy=policy,
        resolver=dns,
        transport=httpx.MockTransport(handler),
        secret_resolver=resolver,
    )

    # 1. HTTPS exact-domain injection works for header + cookie.
    plan = FetchPlan(
        seed_urls=["https://portal.example.com/feed"],
        secret_header_refs={"Authorization": "api_token", "Cookie": "portal_cookie"},
    )
    docs = asyncio.run(fetcher.fetch_plan(plan))
    assert len(docs) == 1
    assert len(seen_requests) == 1
    assert seen_requests[0][1]["authorization"] == secret_val
    assert seen_requests[0][1]["cookie"] == cookie_val

    # 2. HTTP to allowlisted dev loopback injects when 127.0.0.1 is in allowed_domains.
    seen_requests.clear()
    loopback_plan = FetchPlan(
        seed_urls=["http://127.0.0.1:8765/items"],
        secret_header_refs={"Authorization": "api_token"},
    )
    asyncio.run(fetcher.fetch_plan(loopback_plan))
    assert len(seen_requests) == 1
    assert seen_requests[0][1]["authorization"] == secret_val

    # 3. Hop-0 fail-closed cases send ZERO network requests!
    seen_requests.clear()
    fail_cases = [
        # Plain HTTP to non-loopback host
        ("http://portal.example.com/feed", {"Authorization": "api_token"}),
        # Subdomain not in exact allowed_domains
        ("https://sub.portal.example.com/feed", {"Authorization": "api_token"}),
        # Missing secret
        ("https://portal.example.com/feed", {"Authorization": "does_not_exist"}),
        # Cookie kind bound to non-Cookie header
        ("https://portal.example.com/feed", {"X-Api-Key": "portal_cookie"}),
        # Header kind bound to Cookie header
        ("https://portal.example.com/feed", {"Cookie": "api_token"}),
        # Forbidden header name
        ("https://portal.example.com/feed", {"Host": "api_token"}),
        ("https://portal.example.com/feed", {"Proxy-Authorization": "api_token"}),
    ]
    for url, refs in fail_cases:
        with pytest.raises(FetchError) as exc_info:
            asyncio.run(fetcher.fetch_url(url, secret_header_refs=refs))
        assert exc_info.value.code == "secret_binding_error", f"Unexpected code for {url}, {refs}"
    assert seen_requests == []

    # 4. Missing secret_resolver fails closed without sending any request.
    no_resolver_fetcher = Tier1HttpFetcher(
        policy=policy,
        resolver=dns,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(FetchError) as exc_no_res:
        asyncio.run(
            no_resolver_fetcher.fetch_url(
                "https://portal.example.com/feed",
                secret_header_refs={"Authorization": "api_token"},
            )
        )
    assert exc_no_res.value.code == "secret_binding_error"
    assert seen_requests == []


def test_tier1_redirect_stripping_cross_domain_downgrade_port_and_bounce() -> None:
    secret_val = "Bearer redirect-secret-token-777"
    resolver = _InMemorySecretResolver(
        {
            "tok": _FakeSecret(
                name="tok",
                kind="header",
                allowed_domains=frozenset({"portal.example.com"}),
                value=secret_val,
            )
        }
    )
    dns = _StaticDNSResolver(
        {
            "portal.example.com": ["93.184.216.34"],
            "other.example.com": ["93.184.216.35"],
        }
    )

    def _run_redirect_chain(redirect_targets: list[str]) -> list[dict[str, str]]:
        captured_headers: list[dict[str, str]] = []
        step = {"idx": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            captured_headers.append(dict(request.headers))
            idx = step["idx"]
            step["idx"] += 1
            if idx < len(redirect_targets):
                return httpx.Response(302, headers={"location": redirect_targets[idx]})
            return httpx.Response(200, text="done", headers={"content-type": "text/plain"})

        fetcher = Tier1HttpFetcher(
            policy=FetchPolicy(),
            resolver=dns,
            transport=httpx.MockTransport(handler),
            secret_resolver=resolver,
        )
        asyncio.run(
            fetcher.fetch_url(
                "https://portal.example.com/start",
                secret_header_refs={"Authorization": "tok"},
            )
        )
        return captured_headers

    # Same origin (https + exact host + port 443): preserved.
    same_origin = _run_redirect_chain(["https://portal.example.com/next"])
    assert same_origin[0].get("authorization") == secret_val
    assert same_origin[1].get("authorization") == secret_val

    # Cross-domain: stripped on hop 1.
    cross_domain = _run_redirect_chain(["https://other.example.com/landing"])
    assert cross_domain[0].get("authorization") == secret_val
    assert "authorization" not in cross_domain[1]

    # Scheme downgrade (https -> http): stripped on hop 1.
    downgrade = _run_redirect_chain(["http://portal.example.com/insecure"])
    assert downgrade[0].get("authorization") == secret_val
    assert "authorization" not in downgrade[1]

    # Port change (443 -> 8443): stripped on hop 1.
    port_change = _run_redirect_chain(["https://portal.example.com:8443/alt"])
    assert port_change[0].get("authorization") == secret_val
    assert "authorization" not in port_change[1]

    # Bounce redirect (A -> B -> A): stays stripped on hop 2!
    bounce = _run_redirect_chain(
        ["https://other.example.com/hop", "https://portal.example.com/back"]
    )
    assert bounce[0].get("authorization") == secret_val
    assert "authorization" not in bounce[1]
    assert "authorization" not in bounce[2]


def test_tier1_scrubs_secrets_from_fetch_error_messages() -> None:
    secret_val = "SuperOpaqueAuthSecret999888"
    resolver = _InMemorySecretResolver(
        {
            "tok": _FakeSecret(
                name="tok",
                kind="header",
                allowed_domains=frozenset({"portal.example.com"}),
                value=secret_val,
            )
        }
    )

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"upstream failed with header {secret_val} and Cookie: sid=raw123")

    fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=_StaticDNSResolver({"portal.example.com": ["93.184.216.34"]}),
        transport=httpx.MockTransport(failing_handler),
        secret_resolver=resolver,
    )
    with pytest.raises(FetchError) as exc_info:
        asyncio.run(
            fetcher.fetch_url(
                "https://portal.example.com/fail",
                secret_header_refs={"X-Custom-Auth": "tok"},
            )
        )
    assert exc_info.value.code == "network_error"
    assert secret_val not in str(exc_info.value)
    assert "raw123" not in str(exc_info.value)
    assert REDACTED_TOKEN in str(exc_info.value)


# ---------------------------------------------------------------------------
# C3 / C6 / m2 / m3 / S8: Live redaction, RunEventRepository, AuditLog, Settings
# ---------------------------------------------------------------------------


def test_live_secret_redaction_registry_and_cookie_headers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = SecretRedactionRegistry(["initial-api-key-0001"])
    uninstall = install_log_record_redaction(provider=registry.snapshot)
    try:
        logger = logging.getLogger("faren.test.m5.redaction")
        with caplog.at_level(logging.INFO, logger="faren.test.m5.redaction"):
            # Runtime secret added AFTER installing log factory is immediately scrubbed!
            runtime_secret = "runtime-db-secret-xyz-4242"
            registry.add_one(runtime_secret)
            logger.info(
                "debug payload=%s Cookie: sid=abc987 Set-Cookie: pref=hidden123",
                runtime_secret,
            )
        assert len(caplog.records) == 1
        msg = caplog.records[0].getMessage()
        assert runtime_secret not in msg
        assert "abc987" not in msg
        assert "hidden123" not in msg
        assert REDACTED_TOKEN in msg
    finally:
        uninstall()

    # Quoted JSON Cookie & Set-Cookie redaction
    scrubbed = redact_secrets('{"Cookie": "session=secret123", "Set-Cookie": "sid=xyz"}')
    assert "secret123" not in scrubbed
    assert "xyz" not in scrubbed


def test_run_events_audit_log_and_app_settings_repositories(tmp_path: Path) -> None:
    db = Database(tmp_path / "m5_repos.db")

    async def _run() -> None:
        await db.initialize()
        try:
            secret_val = "LIVE-SECRET-SHOULD-NEVER-PERSIST-007"
            base_ts = datetime(2026, 4, 15, 10, 0, 0, tzinfo=UTC)

            def _seed_and_test(conn: sqlite3.Connection) -> None:
                _seed_source_with_spec(
                    conn,
                    source_id="src_1",
                    seed_url="https://portal.example.com/news",
                )
                RadarRepository.insert(
                    conn,
                    RadarRow(
                        radar_id="rad_1",
                        name="Daily Radar",
                        created_at=base_ts,
                        updated_at=base_ts,
                    ),
                )
                RunRepository.insert(
                    conn,
                    RunRow(
                        run_id="run_1",
                        source_id="src_1",
                        spec_version=1,
                        status="running",
                        started_at=base_ts,
                    ),
                )

                # RunRepository.has_running_for_source check (C5)
                assert RunRepository.has_running_for_source(conn, "src_1") is True

                # Insert 3 source events + 1 radar-only event (source_id=None, C6)
                ev_ids = [
                    new_ulid(int((base_ts + timedelta(seconds=i)).timestamp() * 1000))
                    for i in range(4)
                ]
                RunEventRepository.insert(
                    conn,
                    event_id=ev_ids[0],
                    source_id="src_1",
                    run_id="run_1",
                    event_type="run.started",
                    payload={"note": f"token={secret_val}"},
                    created_at=base_ts,
                    secrets=(secret_val,),
                )
                # Oversized UTF-8 payload with Turkish multi-byte chars + secret across boundary
                oversized_blob = ("ğüşiöç" * 2000) + secret_val + ("x" * 5000)
                RunEventRepository.insert(
                    conn,
                    event_id=ev_ids[1],
                    source_id="src_1",
                    run_id="run_1",
                    event_type="run.completed",
                    payload={"huge": oversized_blob},
                    created_at=base_ts + timedelta(seconds=1),
                    secrets=(secret_val,),
                )
                RunEventRepository.insert(
                    conn,
                    event_id=ev_ids[2],
                    source_id="src_1",
                    event_type="spec.updated",
                    payload={"version": 2, "author": "manual"},
                    created_at=base_ts + timedelta(seconds=2),
                    secrets=(secret_val,),
                )
                # Multi-source radar-only event (source_id=None)
                RunEventRepository.insert(
                    conn,
                    event_id=ev_ids[3],
                    source_id=None,
                    radar_id="rad_1",
                    event_type="analyst.completed",
                    payload={"brief_id": "brf_1"},
                    created_at=base_ts + timedelta(seconds=3),
                )

                # Verify raw SQLite bytes <= 16,384 UTF-8 bytes and ZERO secret leakage!
                raw_payloads = [
                    str(r["payload_json"])
                    for r in conn.execute("SELECT payload_json FROM run_events").fetchall()
                ]
                for raw in raw_payloads:
                    assert len(raw.encode("utf-8")) <= RUN_EVENT_PAYLOAD_MAX_BYTES
                    assert secret_val not in raw
                    parsed = json.loads(raw)
                    assert isinstance(parsed, dict)

                # Cursor pagination (newest-first)
                page1 = RunEventRepository.list_for_source(conn, "src_1", limit=2)
                assert [item.event_id for item in page1.items] == [ev_ids[2], ev_ids[1]]
                assert page1.next_cursor is not None
                page2 = RunEventRepository.list_for_source(
                    conn,
                    "src_1",
                    limit=2,
                    cursor=page1.next_cursor,
                )
                assert [item.event_id for item in page2.items] == [ev_ids[0]]
                assert page2.next_cursor is None

                # after_event_id catch-up
                catchup = RunEventRepository.list_for_source(
                    conn,
                    "src_1",
                    after_event_id=ev_ids[0],
                )
                assert [item.event_id for item in catchup.items] == [ev_ids[2], ev_ids[1]]

                # Combining cursor + after_event_id raises InvalidCursorError
                with pytest.raises(InvalidCursorError):
                    RunEventRepository.list_for_source(
                        conn,
                        "src_1",
                        cursor=page1.next_cursor,
                        after_event_id=ev_ids[0],
                    )

                # list_for_run chronological order & list_for_radar
                run_evs = RunEventRepository.list_for_run(conn, "run_1")
                assert [e.event_id for e in run_evs] == [ev_ids[0], ev_ids[1]]
                radar_evs = RunEventRepository.list_for_radar(conn, "rad_1")
                assert len(radar_evs.items) == 1
                assert radar_evs.items[0].source_id is None

                # AuditLogRepository redact-before-truncate <= 8,192 bytes + survives source delete
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="secret.created",
                    resource_type="source",
                    resource_id="src_1",
                    detail={"blob": ("İıĞğ" * 1500) + secret_val},
                    created_at=base_ts,
                    secrets=(secret_val,),
                )
                raw_audit = str(
                    conn.execute("SELECT detail_json FROM audit_log").fetchone()["detail_json"]
                )
                assert len(raw_audit.encode("utf-8")) <= AUDIT_LOG_DETAIL_MAX_BYTES
                assert secret_val not in raw_audit
                assert isinstance(json.loads(raw_audit), dict)

                # Deleting source cascades run_events but preserves audit_log!
                conn.execute("DELETE FROM sources WHERE source_id = 'src_1'")
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM run_events WHERE source_id = 'src_1'"
                    ).fetchone()[0]
                    == 0
                )
                assert len(AuditLogRepository.list_recent(conn, resource_id="src_1")) == 1

                # 90-day prune works on both tables
                old_ts = base_ts - timedelta(days=100)
                AuditLogRepository.insert(
                    conn,
                    actor="system",
                    action="old.event",
                    resource_type="system",
                    resource_id="sys",
                    detail={},
                    created_at=old_ts,
                )
                pruned = AuditLogRepository.prune_older_than(
                    conn, cutoff=base_ts - timedelta(days=90)
                )
                assert pruned == 1

                # AppSettingsRepository ui_locale default & persistence
                assert AppSettingsRepository.get_ui_locale(conn) == "tr"
                assert AppSettingsRepository.set_ui_locale(conn, "en") == "en"
                assert AppSettingsRepository.get_ui_locale(conn) == "en"
                assert AppSettingsRepository.set_ui_locale(conn, "tr") == "tr"
                assert AppSettingsRepository.get_ui_locale(conn) == "tr"

            await db.run(_seed_and_test)

            # DatabaseSecretResolver end-to-end async check
            store = SecretStore(Fernet.generate_key())
            await db.run(
                lambda conn: store.create(
                    conn,
                    name="db_tok",
                    kind="header",
                    value="Bearer db-resolved-999",
                    allowed_domains=["portal.example.com"],
                )
            )
            db_resolver = DatabaseSecretResolver(db, store)
            res = await db_resolver.resolve("db_tok")
            assert res is not None
            assert res.value == "Bearer db-resolved-999"
            assert await db_resolver.resolve("missing") is None
        finally:
            await db.close()

    asyncio.run(_run())
