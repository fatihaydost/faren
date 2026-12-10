"""TDD tests for M2a (m1-m3) and M2b (m3-m7) deferred hardening items."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest

from faren.__main__ import main
from faren.api.app import create_app
from faren.sandbox.base import SandboxRequest, SnapshotReader
from faren.sandbox.docker_config import DockerSandboxConfig
from faren.sandbox.docker_runner import DockerSandboxRunner
from faren.sandbox.image_builder import (
    SANDBOX_IMAGE_ID_FILENAME,
    build_sandbox_image,
    read_persisted_sandbox_image_id,
    write_persisted_sandbox_image_id,
)
from faren.sandbox.run_dir import (
    cleanup_run_dir as real_cleanup_run_dir,
)
from faren.sandbox.run_dir import (
    prepare_run_dir as real_prepare_run_dir,
)
from faren.sandbox.run_dir import (
    read_sandbox_outputs as real_read_sandbox_outputs,
)
from faren.sources.models import ExtractorCode, SnapshotBundle, SnapshotDoc
from faren.storage.instance_lock import (
    INSTANCE_LOCK_FILENAME,
    DataDirInstanceLock,
    InstanceLockError,
)
from faren.testing.forbidden_llm import ForbiddenLLM


@asynccontextmanager
async def _lifespan_client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            yield c


def _sample_bundle() -> tuple[SnapshotBundle, dict[str, bytes]]:
    raw = b"<html><body><h1>Hi</h1></body></html>"
    bundle = SnapshotBundle(
        bundle_id="bnd_hardening_1",
        source_id="src_hardening_1",
        fetched_at=datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
        documents=[
            SnapshotDoc(
                url="https://example.test/page",
                content_type="text/html",
                status_code=200,
                sha256="a" * 64,
                raw_bytes_path="doc_0.html",
            )
        ],
    )
    return bundle, {"doc_0.html": raw}


async def test_m2a_m1_docker_runner_offloads_fs_io_via_to_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2a m1: prepare_run_dir, read_sandbox_outputs, cleanup_run_dir, and sweep run off loop."""
    import faren.sandbox.docker_runner as dr_mod

    loop_thread_id = threading.get_ident()
    observed_threads: dict[str, list[int]] = {
        "prepare": [],
        "read": [],
        "cleanup": [],
        "sweep": [],
    }

    def wrapped_prepare(*args: Any, **kwargs: Any) -> Any:
        observed_threads["prepare"].append(threading.get_ident())
        return real_prepare_run_dir(*args, **kwargs)

    def wrapped_read(*args: Any, **kwargs: Any) -> Any:
        observed_threads["read"].append(threading.get_ident())
        return real_read_sandbox_outputs(*args, **kwargs)

    def wrapped_cleanup(run_dir: Path) -> None:
        observed_threads["cleanup"].append(threading.get_ident())
        real_cleanup_run_dir(run_dir)

    monkeypatch.setattr(dr_mod, "prepare_run_dir", wrapped_prepare)
    monkeypatch.setattr(dr_mod, "read_sandbox_outputs", wrapped_read)
    monkeypatch.setattr(dr_mod, "cleanup_run_dir", wrapped_cleanup)

    fake_image_id = "sha256:" + "1" * 64
    run_base = tmp_path / "sandbox-runs"
    run_base.mkdir()
    stale_dir = run_base / "faren-sb-stale_01"
    stale_dir.mkdir()

    class _FakeProc:
        def __init__(self, rc: int, stdout: bytes, stderr: bytes = b"") -> None:
            self.returncode: int | None = rc
            self._stdout = stdout
            self._stderr = stderr
            self.stdout = _BytesReader(stdout)
            self.stderr = _BytesReader(stderr)

        async def communicate(self) -> tuple[bytes, bytes]:
            return self._stdout, self._stderr

        async def wait(self) -> int:
            assert self.returncode is not None
            return self.returncode

        def kill(self) -> None:
            return None

    class _BytesReader:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload
            self._offset = 0

        async def read(self, n: int = -1) -> bytes:
            if self._offset >= len(self._payload):
                return b""
            if n < 0:
                chunk = self._payload[self._offset :]
                self._offset = len(self._payload)
                return chunk
            chunk = self._payload[self._offset : self._offset + n]
            self._offset += len(chunk)
            return chunk

    def _write_output(path_str: str) -> None:
        Path(path_str).write_text(json.dumps([{"id": "1"}]), encoding="utf-8")

    async def fake_exec(program: str, *args: str, **kwargs: Any) -> Any:
        _ = (program, kwargs)
        if args[:2] == ("image", "inspect"):
            return _FakeProc(0, f"{fake_image_id}\n".encode())
        if args and args[0] == "run":
            # Write a valid output.json into the mounted output file path.
            for idx, arg in enumerate(args):
                if arg == "-v" and idx + 1 < len(args) and ":/out/output.json:rw" in args[idx + 1]:
                    _write_output(args[idx + 1].split(":/out/output.json:rw", 1)[0])
            return _FakeProc(0, b"", b"")
        if args and args[0] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeProc(0, json.dumps(state).encode())
        if args[:2] == ("rm", "-f"):
            return _FakeProc(0, f"{args[2]}\n".encode())
        if args and args[0] == "ps":
            return _FakeProc(0, b"")
        raise AssertionError(f"Unexpected docker command: {args!r}")

    bundle, files = _sample_bundle()
    config = DockerSandboxConfig(run_base_dir=run_base, expected_image_id=fake_image_id)
    runner = DockerSandboxRunner(
        config=config,
        reader_factory=lambda b: SnapshotReader.from_mapping(b, files),
        exec_fn=fake_exec,
    )

    orig_sweep = runner._sweep_stale_run_dirs

    def wrapped_sweep(*args: Any, **kwargs: Any) -> int:
        observed_threads["sweep"].append(threading.get_ident())
        return orig_sweep(*args, **kwargs)

    monkeypatch.setattr(runner, "_sweep_stale_run_dirs", wrapped_sweep)

    reap = await runner.reap_orphans()
    assert reap.run_dirs_removed == 1

    result = await runner.run(
        SandboxRequest(
            run_id="run_thread_1",
            snapshot=bundle,
            extractor=ExtractorCode(source="def extract(reader, log):\n    return []\n"),
            timeout_s=5.0,
        )
    )
    assert result.status == "ok"
    assert result.records == [{"id": "1"}]

    assert observed_threads["prepare"] and all(
        tid != loop_thread_id for tid in observed_threads["prepare"]
    )
    assert observed_threads["read"] and all(
        tid != loop_thread_id for tid in observed_threads["read"]
    )
    assert observed_threads["cleanup"] and all(
        tid != loop_thread_id for tid in observed_threads["cleanup"]
    )
    assert observed_threads["sweep"] and all(
        tid != loop_thread_id for tid in observed_threads["sweep"]
    )


def test_m2a_m2_persisted_sandbox_image_id_roundtrip_and_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2a m2: persisted sandbox Image ID round-trips, fails closed, and honors priority."""
    id_file = tmp_path / SANDBOX_IMAGE_ID_FILENAME
    assert read_persisted_sandbox_image_id(id_file) is None

    persisted_id = "sha256:" + "b" * 64
    env_id = "sha256:" + "c" * 64
    explicit_id = "sha256:" + "d" * 64

    write_persisted_sandbox_image_id(id_file, persisted_id)
    assert read_persisted_sandbox_image_id(id_file) == persisted_id

    # Priority: explicit > env > persisted > None.
    cfg_from_file = DockerSandboxConfig.from_env(
        tmp_path / "runs",
        env={},
        persisted_image_id_path=id_file,
    )
    assert cfg_from_file.expected_image_id == persisted_id

    cfg_from_env = DockerSandboxConfig.from_env(
        tmp_path / "runs",
        env={"FAREN_SANDBOX_IMAGE_DIGEST": env_id},
        persisted_image_id_path=id_file,
    )
    assert cfg_from_env.expected_image_id == env_id

    cfg_explicit = DockerSandboxConfig.from_env(
        tmp_path / "runs",
        env={"FAREN_SANDBOX_IMAGE_DIGEST": env_id},
        expected_image_id=explicit_id,
        persisted_image_id_path=id_file,
    )
    assert cfg_explicit.expected_image_id == explicit_id

    # Corrupt file fails closed.
    id_file.write_text("not-a-digest\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_persisted_sandbox_image_id(id_file)

    # Symlink fails closed.
    target = tmp_path / "real_id"
    target.write_text(persisted_id + "\n", encoding="utf-8")
    link = tmp_path / "symlink_id"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        read_persisted_sandbox_image_id(link)

    # build_sandbox_image + CLI persist to data dir when configured.
    fake_id = "sha256:" + "e" * 64

    class _FakeProc:
        def __init__(self, rc: int, out: bytes) -> None:
            self.returncode = rc
            self._out = out

        async def communicate(self) -> tuple[bytes, bytes]:
            return self._out, b""

        def kill(self) -> None:
            return None

    async def _fake_exec(*cmd: str, **kwargs: Any) -> _FakeProc:
        _ = kwargs
        if len(cmd) >= 2 and cmd[1] == "build":
            return _FakeProc(0, b"ok\n")
        if len(cmd) >= 3 and cmd[1] == "image" and cmd[2] == "inspect":
            return _FakeProc(0, f"{fake_id}\n".encode())
        raise AssertionError(cmd)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    db_file = tmp_path / "cli_data" / "faren.db"
    monkeypatch.setenv("FAREN_DB_PATH", str(db_file))

    build_sandbox_image(tag="faren-sandbox:unit", persist_image_id_path=tmp_path / "explicit-id")
    assert read_persisted_sandbox_image_id(tmp_path / "explicit-id") == fake_id

    main(["sandbox", "build", "--tag", "faren-sandbox:cli"])
    assert read_persisted_sandbox_image_id(db_file.parent / SANDBOX_IMAGE_ID_FILENAME) == fake_id


async def test_m2a_m3_m2b_m5_memory_isolation_and_single_instance_flock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2a m3 + M2b m5: :memory: gets ephemeral tempdir; file DB enforces single-instance flock."""
    # 1. :memory: DB must NOT use default_data/sandbox-runs and must clean up its ephemeral dir.
    default_data = tmp_path / "default_data"
    monkeypatch.setenv("FAREN_DB_PATH", str(default_data / "faren.db"))
    mem_app = create_app(db_path=Path(":memory:"), llm=ForbiddenLLM())
    async with _lifespan_client(mem_app) as client:
        assert (await client.get("/api/health")).status_code == 200
        ephemeral_run_dir: Path = mem_app.state.sandbox_run_base_dir
        assert ephemeral_run_dir.parent != default_data
        assert ephemeral_run_dir.parent.exists()
    assert not ephemeral_run_dir.parent.exists()

    # 2. File-backed DB enforces single-instance flock across concurrent lifespans.
    db_path = tmp_path / "live_data" / "faren.db"
    app_one = create_app(db_path=db_path, llm=ForbiddenLLM())
    app_two = create_app(db_path=db_path, llm=ForbiddenLLM())

    async with _lifespan_client(app_one) as client_one:
        assert (await client_one.get("/api/health")).status_code == 200
        assert (db_path.parent / INSTANCE_LOCK_FILENAME).exists()
        with pytest.raises(InstanceLockError, match="Another Faren instance"):
            async with _lifespan_client(app_two):
                pass

    # After app_one shuts down, app_two acquires the lock cleanly.
    async with _lifespan_client(app_two) as client_two:
        assert (await client_two.get("/api/health")).status_code == 200

    # 3. Symlink lock file is rejected fail-closed.
    lock_target = tmp_path / "other_lock"
    lock_target.write_text("", encoding="utf-8")
    symlink_lock = tmp_path / "sym_data" / INSTANCE_LOCK_FILENAME
    symlink_lock.parent.mkdir()
    os.symlink(lock_target, symlink_lock)
    with pytest.raises(InstanceLockError):
        DataDirInstanceLock(symlink_lock).acquire()


async def test_m2b_m3_router_wraps_validator_timeout_and_budget_db_errors() -> None:
    """M2b m3: validator timeout and budget finalize/reserve DB errors wrap into LLMRouterError."""
    import sqlite3

    from pydantic import BaseModel, SecretStr

    from faren.llm import (
        FakeLLM,
        LLMBudgetPersistenceError,
        LLMRouter,
        LLMRouterError,
        LLMValidatorTimeoutError,
        ModelTarget,
        RawLLMOutcome,
        RouterConfig,
    )

    class _Out(BaseModel):
        ok: bool

    target = ModelTarget(
        name="fake-primary",
        provider="fake",
        model="fake-model",
        api_key=SecretStr("sk-or-v1-secret-val-timeout-999"),
    )
    config = RouterConfig(chains={"canary": [target]}, call_deadline_s=0.1, pass_backoff_s=0.0)

    # 1. Validator timeout is BOTH LLMRouterError and TimeoutError.
    fake = FakeLLM(
        responses={
            "fake-primary": [RawLLMOutcome(text='{"ok": true}', prompt_tokens=10, total_tokens=15)]
        }
    )
    router = LLMRouter(config, fake)

    async def slow_validator(_parsed: _Out) -> None:
        await asyncio.sleep(5.0)

    with pytest.raises(LLMValidatorTimeoutError) as val_exc:
        await router.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "check"}],
            response_model=_Out,
            budget_key="source:val_to",
            call_deadline_s=0.05,
            validator=slow_validator,
        )
    assert isinstance(val_exc.value, LLMRouterError)
    assert isinstance(val_exc.value, TimeoutError)

    # 2. _finalize_reservation DB error wraps into LLMBudgetPersistenceError (LLMRouterError).
    class _FailingSettleStore:
        async def reserve(
            self,
            budget_key: str,
            estimated_tokens: int,
            *,
            source_daily_limit: int | None,
            global_daily_limit: int | None,
        ) -> str:
            _ = (budget_key, estimated_tokens, source_daily_limit, global_daily_limit)
            return "res_1"

        async def settle(self, reservation_id: str, actual_tokens: int) -> int:
            _ = (reservation_id, actual_tokens)
            raise sqlite3.OperationalError("database is locked sk-or-v1-secret-val-timeout-999")

        async def release(self, reservation_id: str) -> int:
            _ = reservation_id
            raise sqlite3.OperationalError("database is locked")

        async def daily_total(
            self,
            scope: Literal["source", "global"],
            budget_key: str,
            *,
            day_utc: str | None = None,
        ) -> int:
            _ = (scope, budget_key, day_utc)
            return 0

    fake_ok = FakeLLM(
        responses={
            "fake-primary": [RawLLMOutcome(text='{"ok": true}', prompt_tokens=10, total_tokens=15)]
        }
    )
    router_db = LLMRouter(config, fake_ok, budget_store=_FailingSettleStore())
    with pytest.raises(LLMBudgetPersistenceError) as db_exc:
        await router_db.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "check"}],
            response_model=_Out,
            budget_key="source:db_err",
            daily_token_budget=1000,
        )
    assert isinstance(db_exc.value, LLMRouterError)
    assert "sk-or-v1-secret-val-timeout-999" not in str(db_exc.value)


def test_m2b_m4_redacts_basic_and_non_authorization_secret_headers() -> None:
    """M2b m4: header/JSON/dict secrets scrub cleanly while plain 'basic' prose stays intact."""
    from faren.llm import (
        ModelTarget,
        OpenAICompatTransport,
        assert_cassette_json_safe,
        redact_secrets,
    )

    sample = (
        "Authorization: Basic dXNlcjpzdXBlcnNlY3JldA== "
        "X-API-Key: topsecret-xkey-12345 "
        "Proxy-Authorization: Bearer proxytoken999 "
        "x-auth-token=authtok888"
    )
    scrubbed = redact_secrets(sample)
    assert "dXNlcjpzdXBlcnNlY3JldA==" not in scrubbed
    assert "topsecret-xkey-12345" not in scrubbed
    assert "proxytoken999" not in scrubbed
    assert "authtok888" not in scrubbed

    # Quoted JSON, Python dict repr, and quoted header forms must be scrubbed (Fable I2, Opus W2).
    for quoted_sample, secret_val in (
        ("headers={'x-api-key': 'supersecretvalue123'}", "supersecretvalue123"),
        ('{"x-api-key": "supersecretvalue456"}', "supersecretvalue456"),
        ('x-api-key: "supersecretvalue789"', "supersecretvalue789"),
        ('{"Authorization": "Basic dXNlcjpwYXNz"}', "dXNlcjpwYXNz"),
        ("headers={'Proxy-Authorization': 'Basic cHJveHk6cGFzcw=='}", "cHJveHk6cGFzcw=="),
    ):
        redacted_quoted = redact_secrets(quoted_sample)
        assert secret_val not in redacted_quoted, quoted_sample
        assert "[REDACTED]" in redacted_quoted

    # Plain English prose containing "basic" or "Basic" must stay intact (Fable I1, Opus F1/W1).
    for prose in (
        "Use basic selectors to find rows",
        "Basic validation failed for field title",
        "The basic idea is simple",
        "Here is a basic summary of records",
    ):
        assert redact_secrets(prose) == prose

    # Cassette safety guard must allow natural-language prose mentioning "basic" or "api-key:"
    # while still refusing secret header keys and header-context Basic / X-API-Key values.
    assert_cassette_json_safe('{"response": {"content": "The basic idea is simple"}}')
    assert_cassette_json_safe('{"content": "Extract basic information from the page"}')
    assert_cassette_json_safe('{"content": "the api-key: field is shown"}')

    transport = OpenAICompatTransport(
        default_headers={
            "Authorization": "Basic ZGVmYXVsdGJhc2lj",
            "X-API-Key": "hdr-secret-key-xyz",
            "X-Auth-Token": "hdr-auth-tok-abc",
        }
    )
    target = ModelTarget(
        name="t", provider="openai_compat", model="m", base_url="http://127.0.0.1:9"
    )
    collected = transport._collect_secrets(target)
    assert "ZGVmYXVsdGJhc2lj" in collected
    assert "hdr-secret-key-xyz" in collected
    assert "hdr-auth-tok-abc" in collected

    with pytest.raises(ValueError, match="x-api-key|secret header"):
        assert_cassette_json_safe('{"headers": {"X-API-Key": "abc"}}')
    with pytest.raises(ValueError, match="secret header|Basic"):
        assert_cassette_json_safe('{"note": "Authorization: Basic dXNlcjpwYXNz"}')
    with pytest.raises(ValueError, match="secret header"):
        assert_cassette_json_safe('{"note": "X-API-Key: supersecret999"}')


def _write_corrupt_pin_file(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    (db_path.parent / SANDBOX_IMAGE_ID_FILENAME).write_text("corrupt-pin\n", encoding="utf-8")


async def test_m2a_m2_corrupt_pin_keeps_app_up_and_fails_code_runner_closed(
    tmp_path: Path,
) -> None:
    """Fable m2 / Opus W3: corrupt sandbox-image-id degrades code runner without crashing app."""
    db_path = tmp_path / "corrupt_pin_data" / "faren.db"
    _write_corrupt_pin_file(db_path)

    app = create_app(db_path=db_path, llm=ForbiddenLLM())
    async with _lifespan_client(app) as client:
        assert (await client.get("/api/health")).status_code == 200
        bundle, _ = _sample_bundle()
        res = await app.state.sandbox_runner.run(
            SandboxRequest(
                run_id="run_corrupt_pin",
                snapshot=bundle,
                extractor=ExtractorCode(source="def extract(reader, log):\n    return []\n"),
                timeout_s=5.0,
            )
        )
        assert res.status == "sandbox_unavailable"
        assert "Invalid Docker sandbox configuration/pin" in res.stderr_tail


async def test_m2b_m6_openai_transport_uses_trust_env_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2b m6: AsyncOpenAI uses trust_env=False http_client so proxies cannot hijack requests."""
    from faren.llm import ModelTarget, OpenAICompatTransport

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")

    transport = OpenAICompatTransport()
    try:
        target = ModelTarget(
            name="loopback",
            provider="openai_compat",
            model="local-test",
            base_url="http://127.0.0.1:19999/v1",
        )
        client = transport.get_client(target)
        http_client: Any = getattr(client, "_client", None)
        assert http_client is not None
        assert getattr(http_client, "_trust_env", None) is False
    finally:
        await transport.aclose()


def test_m2b_m7_pyproject_pins_openai_upper_bound() -> None:
    """M2b m7: pyproject.toml pins openai>=3.0.0,<4."""
    import tomllib

    pyproject = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())
    deps: list[str] = pyproject["project"]["dependencies"]
    openai_deps = [d for d in deps if d.startswith("openai")]
    assert openai_deps == ["openai>=3.0.0,<4"]
