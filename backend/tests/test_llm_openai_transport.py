"""Offline wire tests for OpenAICompatTransport, FaultInjectionLLMStub, and secret redaction."""

from __future__ import annotations

import io
import logging
import socket
import sys
import time
import traceback
from collections.abc import Generator
from typing import Any

import httpx
import openai
import pytest
from pydantic import BaseModel, ConfigDict, SecretStr

from faren.llm import openai_transport as transport_module
from faren.llm.guards import is_truncated_reason
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.openai_transport import OpenAICompatTransport
from faren.llm.redaction import (
    REDACTED_TOKEN,
    SecretRedactionFilter,
    install_log_record_redaction,
    install_secret_redaction_on_handler,
    redact_secrets,
)
from faren.llm.router import (
    LLMRouter,
    LLMTransport,
    TransportConnectionError,
    TransportProviderError,
    TransportRateLimitError,
    TransportStatusError,
    TransportTimeoutError,
)
from tests.support.llm_stub_server import FaultInjectionLLMStub, StubResponse


class _SampleReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str


def _make_target(
    base_url: str,
    *,
    name: str = "stub-primary",
    model: str = "meta/muse-ember-1.1:free",
    api_key: str = "sk-or-v1-SYNTHETIC-TEST-KEY-123456",
    extra_body: dict[str, Any] | None = None,
    timeout_s: float = 5.0,
    max_tokens: int = 256,
    supports_structured_output: bool = True,
) -> ModelTarget:
    return ModelTarget(
        name=name,
        provider="openai_compat",
        model=model,
        base_url=base_url,
        api_key=SecretStr(api_key),
        extra_body=extra_body if extra_body is not None else {},
        timeout_s=timeout_s,
        max_tokens=max_tokens,
        supports_structured_output=supports_structured_output,
    )


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def _restore_log_record_factory() -> Generator[None, None, None]:
    original = logging.getLogRecordFactory()
    try:
        yield
    finally:
        logging.setLogRecordFactory(original)


async def test_openai_transport_enforces_max_retries_zero_and_single_http_call_on_429() -> None:
    """OpenAICompatTransport sets max_retries=0, plain float timeout, and fires 1 call on 429."""
    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_status(
            429,
            body={"error": {"message": "Rate limit exceeded"}},
            retry_after="0.2",
        )
        transport = OpenAICompatTransport()
        assert isinstance(transport, LLMTransport)
        target = _make_target(stub.base_url, timeout_s=3.5)

        try:
            client = transport.get_client(target, timeout_s=3.5)
            assert client.max_retries == 0
            assert isinstance(client.timeout, float)
            assert not isinstance(client.timeout, httpx.Timeout)
            assert client.timeout == pytest.approx(3.5)

            with pytest.raises(TransportRateLimitError) as exc_info:
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "ping"}],
                    max_tokens=128,
                    temperature=0.0,
                    timeout_s=3.5,
                    response_format={"type": "json_object"},
                )

            assert exc_info.value.status_code == 429
            assert stub.request_count == 1

            # Client reuse for the same endpoint + API key.
            assert transport.get_client(target, timeout_s=3.5) is client
        finally:
            await transport.aclose()

        # After aclose(), a new client is created cleanly on next access.
        recreated = transport.get_client(target, timeout_s=2.0)
        try:
            assert recreated is not client
            assert recreated.max_retries == 0
            assert isinstance(recreated.timeout, float)
        finally:
            await transport.aclose()


async def test_openai_transport_maps_500_503_401_402_404_and_timeout_and_connection_error_including_httpx2_fallback(  # noqa: E501
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Maps HTTP 5xx/4xx, real timeouts, connection errors, and httpx2 present/absent paths."""
    async with FaultInjectionLLMStub() as stub:
        transport = OpenAICompatTransport()
        target = _make_target(stub.base_url, timeout_s=5.0)
        try:
            for status_code in (500, 503, 401, 402, 404):
                stub.enqueue_status(
                    status_code,
                    body={"error": {"message": f"Upstream status {status_code}"}},
                )
                with pytest.raises(TransportStatusError) as exc_info:
                    await transport.invoke(
                        target,
                        [{"role": "user", "content": f"trigger {status_code}"}],
                        max_tokens=64,
                        temperature=0.0,
                        timeout_s=5.0,
                        response_format=None,
                    )
                assert exc_info.value.status_code == status_code
                assert not isinstance(exc_info.value, TransportRateLimitError)

            assert stub.request_count == 5

            # Real wire timeout against delayed stub response (plain float timeout_s).
            stub.enqueue_completion('{"answer": "late"}', delay_s=0.6)
            started = time.monotonic()
            with pytest.raises(TransportTimeoutError):
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "slow request"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=0.1,
                    response_format=None,
                )
            elapsed_s = time.monotonic() - started
            assert elapsed_s < 0.55

            # Real connection error against a closed loopback port (zero external network).
            closed_port = _unused_loopback_port()
            dead_target = _make_target(f"http://127.0.0.1:{closed_port}/v1", timeout_s=2.0)
            with pytest.raises(TransportConnectionError):
                await transport.invoke(
                    dead_target,
                    [{"role": "user", "content": "connect refused"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=2.0,
                    response_format=None,
                )

            # B-R3: verify conditional httpx2 PRESENT branch maps TimeoutException & ConnectError.
            import httpx2

            present_timeouts, present_conns = transport_module._load_httpx2_exception_types()
            assert httpx2.TimeoutException in present_timeouts
            assert httpx2.TransportError in present_conns

            client = transport.get_client(target, timeout_s=2.0)

            async def _raise_httpx2_timeout(*_args: Any, **_kwargs: Any) -> Any:
                raise httpx2.ReadTimeout("simulated httpx2 read timeout")

            monkeypatch.setattr(client.chat.completions, "create", _raise_httpx2_timeout)
            with pytest.raises(TransportTimeoutError, match="timed out"):
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "httpx2 timeout"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=2.0,
                    response_format=None,
                )

            async def _raise_httpx_timeout(*_args: Any, **_kwargs: Any) -> Any:
                raise httpx.ReadTimeout("simulated httpx read timeout")

            monkeypatch.setattr(client.chat.completions, "create", _raise_httpx_timeout)
            with pytest.raises(TransportTimeoutError, match="timed out"):
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "httpx timeout"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=2.0,
                    response_format=None,
                )

            async def _raise_builtin_timeout(*_args: Any, **_kwargs: Any) -> Any:
                raise TimeoutError("simulated asyncio timeout")

            monkeypatch.setattr(client.chat.completions, "create", _raise_builtin_timeout)
            with pytest.raises(TransportTimeoutError, match="timed out"):
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "builtin timeout"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=2.0,
                    response_format=None,
                )

            async def _raise_httpx2_connect(*_args: Any, **_kwargs: Any) -> Any:
                raise httpx2.ConnectError("simulated httpx2 connect error")

            monkeypatch.setattr(client.chat.completions, "create", _raise_httpx2_connect)
            with pytest.raises(TransportConnectionError, match="connection"):
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "httpx2 connect"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=2.0,
                    response_format=None,
                )

            # B-R3: verify conditional httpx2 ABSENT branch handles ImportError cleanly.
            monkeypatch.setitem(sys.modules, "httpx2", None)
            absent_timeouts, absent_conns = transport_module._load_httpx2_exception_types()
            assert absent_timeouts == ()
            assert absent_conns == ()
            fallback_timeout_types = transport_module._build_timeout_exceptions(absent_timeouts)
            fallback_conn_types = transport_module._build_connection_exceptions(absent_conns)
            assert openai.APITimeoutError in fallback_timeout_types
            assert httpx.TimeoutException in fallback_timeout_types
            assert TimeoutError in fallback_timeout_types
            assert openai.APIConnectionError in fallback_conn_types
            assert httpx.TransportError in fallback_conn_types
        finally:
            await transport.aclose()


async def test_openai_transport_detects_http_200_error_body_and_empty_choices_as_provider_error() -> (  # noqa: E501
    None
):
    """HTTP 200 error payloads and empty choices return RawLLMOutcome(provider_error=...)."""
    secret = "sk-or-v1-SYNTHETIC-HTTP200-LEAK-7777"
    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_200_error(
            message=f"Upstream overloaded for key {secret}",
            code=502,
        )
        stub.enqueue_empty_choices()
        stub.enqueue_completion('{"answer": "recovered"}')

        transport = OpenAICompatTransport()
        primary = _make_target(stub.base_url, name="primary-stub", api_key=secret)
        secondary = _make_target(stub.base_url, name="secondary-stub", api_key=secret)
        try:
            outcome_err = await transport.invoke(
                primary,
                [{"role": "user", "content": "case 1"}],
                max_tokens=128,
                temperature=0.0,
                timeout_s=5.0,
                response_format={"type": "json_object"},
            )
            assert outcome_err.provider_error is not None
            assert "502" in outcome_err.provider_error or "overloaded" in outcome_err.provider_error
            assert secret not in outcome_err.provider_error

            outcome_empty = await transport.invoke(
                primary,
                [{"role": "user", "content": "case 2"}],
                max_tokens=128,
                temperature=0.0,
                timeout_s=5.0,
                response_format={"type": "json_object"},
            )
            assert outcome_empty.provider_error is not None
            assert "empty choices" in outcome_empty.provider_error.lower()

            # End-to-end verification: LLMRouter fails over from HTTP 200 error to healthy target.
            stub.reset()
            stub.enqueue_200_error(message="Provider returned error", code=502)
            stub.enqueue_completion(
                '{"answer": "ok-after-failover"}',
                prompt_tokens=21,
                completion_tokens=9,
                total_tokens=30,
            )
            router = LLMRouter(
                RouterConfig(chains={"analyst": [primary, secondary]}),
                transport=transport,
            )
            result = await router.complete_structured(
                role="analyst",
                messages=[{"role": "user", "content": "give answer"}],
                response_model=_SampleReply,
                budget_key="src_http200_test",
            )
            assert result.parsed == _SampleReply(answer="ok-after-failover")
            assert [a.status for a in result.attempts] == ["provider_error", "ok"]
            assert result.target_name == "secondary-stub"
        finally:
            await transport.aclose()


async def test_openai_transport_detects_truncation_via_finish_reason_length_and_stop_reason_max_tokens() -> (  # noqa: E501
    None
):
    """Detects truncation via finish_reason='length' and gateway stop_reason='max_tokens' (b5)."""
    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_truncated(
            content='{"answer": "cut off',
            via="finish_reason",
            prompt_tokens=120,
            completion_tokens=4096,
            reasoning_tokens=3500,
        )
        stub.enqueue_truncated(
            content='{"answer": "cut choice',
            via="choice_stop_reason",
            prompt_tokens=100,
            completion_tokens=2048,
            reasoning_tokens=1024,
        )
        stub.enqueue_truncated(
            content='{"answer": "cut top',
            via="top_stop_reason",
            prompt_tokens=90,
            completion_tokens=1024,
            reasoning_tokens=None,
        )

        transport = OpenAICompatTransport()
        target = _make_target(stub.base_url)
        try:
            out_finish = await transport.invoke(
                target,
                [{"role": "user", "content": "trunc 1"}],
                max_tokens=4096,
                temperature=0.0,
                timeout_s=5.0,
                response_format={"type": "json_object"},
            )
            assert out_finish.finish_reason == "length"
            assert is_truncated_reason(out_finish.finish_reason)
            assert out_finish.prompt_tokens == 120
            assert out_finish.completion_tokens == 4096
            assert out_finish.total_tokens == 4216
            assert out_finish.reasoning_tokens == 3500

            out_choice_stop = await transport.invoke(
                target,
                [{"role": "user", "content": "trunc 2"}],
                max_tokens=2048,
                temperature=0.0,
                timeout_s=5.0,
                response_format={"type": "json_object"},
            )
            assert out_choice_stop.finish_reason == "length"
            assert is_truncated_reason(out_choice_stop.finish_reason)
            assert out_choice_stop.reasoning_tokens == 1024

            out_top_stop = await transport.invoke(
                target,
                [{"role": "user", "content": "trunc 3"}],
                max_tokens=1024,
                temperature=0.0,
                timeout_s=5.0,
                response_format={"type": "json_object"},
            )
            assert out_top_stop.finish_reason == "length"
            assert is_truncated_reason(out_top_stop.finish_reason)
            assert out_top_stop.reasoning_tokens == 0

            # Non-streaming only in M2b (b5): verify no request enabled streaming.
            assert all(req.body.get("stream") in (None, False) for req in stub.requests)
        finally:
            await transport.aclose()


async def test_openai_transport_forwards_extra_body_omits_response_format_when_none_and_redacts_api_key(  # noqa: E501
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forwards extra_body, omits response_format when None, handles empty key, and redacts keys."""
    secret = "sk-or-v1-SYNTHETIC-CANARY-998877665544"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-leak-must-not-be-sent")

    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_completion(
            '{"answer": "with-extra"}',
            prompt_tokens=15,
            completion_tokens=7,
            total_tokens=22,
            reasoning_tokens=3,
        )
        stub.enqueue_completion('```json\n{"answer": "fenced"}\n```')
        stub.enqueue_completion('{"answer": "no-key-local"}')
        stub.enqueue_echo_auth_error(status_code=401)
        stub.enqueue_echo_auth_error(status_code=500)

        transport = OpenAICompatTransport()
        try:
            # 1. With extra_body and response_format present.
            target_with_extra = _make_target(
                stub.base_url,
                api_key=secret,
                extra_body={"reasoning": {"effort": "low"}},
            )
            out1 = await transport.invoke(
                target_with_extra,
                [{"role": "user", "content": "hello"}],
                max_tokens=256,
                temperature=0.2,
                timeout_s=5.0,
                response_format={"type": "json_object"},
            )
            assert out1.text == '{"answer": "with-extra"}'
            assert out1.finish_reason == "stop"
            assert out1.reasoning_tokens == 3

            req1 = stub.requests[0]
            assert req1.body["model"] == target_with_extra.model
            assert req1.body["reasoning"] == {"effort": "low"}
            assert req1.body["response_format"] == {"type": "json_object"}
            assert req1.body["max_tokens"] == 256
            assert req1.body["temperature"] == pytest.approx(0.2)
            assert req1.headers["authorization"] == f"Bearer {secret}"

            # 2. response_format=None and empty extra_body must omit response_format from wire JSON.
            target_fenced = _make_target(
                stub.base_url,
                api_key=secret,
                extra_body={},
                supports_structured_output=False,
            )
            out2 = await transport.invoke(
                target_fenced,
                [{"role": "user", "content": "hello fenced"}],
                max_tokens=128,
                temperature=0.0,
                timeout_s=5.0,
                response_format=None,
            )
            assert "fenced" in out2.text
            req2 = stub.requests[1]
            assert "response_format" not in req2.body
            assert "reasoning" not in req2.body

            # 3. Empty api_key for local openai_compat must NOT fall back to OPENAI_API_KEY env var.
            target_local_no_key = _make_target(stub.base_url, api_key="")
            out3 = await transport.invoke(
                target_local_no_key,
                [{"role": "user", "content": "local ollama"}],
                max_tokens=128,
                temperature=0.0,
                timeout_s=5.0,
                response_format=None,
            )
            assert out3.text == '{"answer": "no-key-local"}'
            req3 = stub.requests[2]
            assert "authorization" not in req3.headers
            assert "sk-env-leak-must-not-be-sent" not in req3.headers.get("authorization", "")

            # 4. Upstream 401/500 echoing Authorization header MUST be scrubbed in raised errors.
            for expected_code in (401, 500):
                with pytest.raises(TransportStatusError) as exc_info:
                    await transport.invoke(
                        target_with_extra,
                        [{"role": "user", "content": f"leak {expected_code}"}],
                        max_tokens=64,
                        temperature=0.0,
                        timeout_s=5.0,
                        response_format=None,
                    )
                assert exc_info.value.status_code == expected_code
                assert secret not in str(exc_info.value)
                assert REDACTED_TOKEN in str(exc_info.value)
                formatted_tb = "".join(
                    traceback.format_exception(
                        type(exc_info.value), exc_info.value, exc_info.value.__traceback__
                    )
                )
                assert secret not in formatted_tb
        finally:
            await transport.aclose()


def test_secret_redaction_helpers_scrub_child_loggers_args_and_tracebacks(
    _restore_log_record_factory: None,
) -> None:
    """Redaction scrubs explicit secrets, Bearer/sk-or-v1 patterns, and child loggers (b1)."""
    synthetic_key = "sk-or-v1-SYNTHETIC-CANARY-998877665544"
    custom_secret = "my-custom-opaque-token-42"

    # Direct redact_secrets checks: explicit secrets + Bearer + OpenRouter patterns.
    raw = (
        f"Authorization: Bearer {custom_secret} failed with key={synthetic_key} "
        "and backup Bearer plain-bearer-token-999"
    )
    scrubbed = redact_secrets(raw, [custom_secret])
    assert custom_secret not in scrubbed
    assert synthetic_key not in scrubbed
    assert "plain-bearer-token-999" not in scrubbed
    assert REDACTED_TOKEN in scrubbed

    # Handler-level filter scrubs child loggers (openai._base_client, httpx._client) propagating up.
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(name)s:%(levelname)s:%(message)s"))
    flt = install_secret_redaction_on_handler(handler, [synthetic_key, custom_secret])
    assert isinstance(flt, SecretRedactionFilter)
    # Idempotent re-install reuses existing filter on handler.
    assert install_secret_redaction_on_handler(handler, [synthetic_key]) is flt

    parent_logger = logging.getLogger("faren_test_redaction_parent")
    child_logger = logging.getLogger("faren_test_redaction_parent.openai._base_client")
    parent_logger.setLevel(logging.DEBUG)
    parent_logger.propagate = False
    parent_logger.addHandler(handler)
    try:
        child_logger.warning("sending header Authorization: Bearer %s", synthetic_key)
        try:
            raise RuntimeError(f"Upstream rejected {custom_secret} and {synthetic_key}")
        except RuntimeError:
            child_logger.exception("boom with %s", custom_secret)

        output = stream.getvalue()
        assert synthetic_key not in output
        assert custom_secret not in output
        assert REDACTED_TOKEN in output
    finally:
        parent_logger.removeHandler(handler)

    # LogRecordFactory-level redaction scrubs ANY child logger even before reaching handlers (b1).
    capture_stream = io.StringIO()
    plain_handler = logging.StreamHandler(capture_stream)
    plain_handler.setFormatter(logging.Formatter("%(name)s:%(message)s"))
    openai_child = logging.getLogger("openai._base_client")
    httpx_child = logging.getLogger("httpx._client")
    prev_openai_propagate = openai_child.propagate
    prev_httpx_propagate = httpx_child.propagate
    openai_child.propagate = False
    httpx_child.propagate = False
    openai_child.setLevel(logging.DEBUG)
    httpx_child.setLevel(logging.DEBUG)
    openai_child.addHandler(plain_handler)
    httpx_child.addHandler(plain_handler)

    uninstall = install_log_record_redaction([synthetic_key, custom_secret])
    try:
        openai_child.debug("HTTP request Authorization: Bearer %s", synthetic_key)
        httpx_child.info("Token leaked: %s", custom_secret)
        try:
            raise ValueError(f"Bad credential {synthetic_key}")
        except ValueError:
            openai_child.exception("Failed call")

        captured = capture_stream.getvalue()
        assert synthetic_key not in captured
        assert custom_secret not in captured
        assert REDACTED_TOKEN in captured
    finally:
        uninstall()
        openai_child.removeHandler(plain_handler)
        httpx_child.removeHandler(plain_handler)
        openai_child.propagate = prev_openai_propagate
        httpx_child.propagate = prev_httpx_propagate


async def test_openai_transport_handles_http_200_non_json_html_and_malformed_json_with_clean_failover() -> (  # noqa: E501
    None
):
    """HTTP 200 HTML, malformed JSON, and non-object JSON payloads trigger clean failover."""
    secret = "sk-or-v1-SYNTHETIC-HTTP200-HTML-4242"

    async with FaultInjectionLLMStub() as stub:
        stub.enqueue(
            StubResponse(
                status_code=200,
                text_body=f"<html><body>502 Bad Gateway for {secret}</body></html>",
                headers={"Content-Type": "text/html"},
            )
        )
        stub.enqueue(
            StubResponse(
                status_code=200,
                text_body=f"{{not valid json {secret}",
                headers={"Content-Type": "application/json"},
            )
        )
        stub.enqueue(
            StubResponse(
                status_code=200,
                text_body="null",
                headers={"Content-Type": "application/json"},
            )
        )
        stub.enqueue(
            StubResponse(
                status_code=200,
                text_body="[1, 2, 3]",
                headers={"Content-Type": "application/json"},
            )
        )
        stub.enqueue(
            StubResponse(
                status_code=200,
                text_body=f'"ok {secret}"',
                headers={"Content-Type": "application/json"},
            )
        )
        stub.enqueue(
            StubResponse(
                status_code=200,
                text_body='{"choices": "not-a-list", "usage": "bad"}',
                headers={"Content-Type": "application/json"},
            )
        )

        target = _make_target(stub.base_url, name="bad-200-target", api_key=secret)
        async with OpenAICompatTransport() as transport:
            # 1. HTTP 200 text/html -> RawLLMOutcome(provider_error=...) with secret redacted.
            out_html = await transport.invoke(
                target,
                [{"role": "user", "content": "html 200"}],
                max_tokens=64,
                temperature=0.0,
                timeout_s=5.0,
                response_format=None,
            )
            assert out_html.provider_error is not None
            assert secret not in out_html.provider_error
            assert REDACTED_TOKEN in out_html.provider_error

            # 2. HTTP 200 malformed JSON -> TransportProviderError (redacted, no JSONDecodeError).
            with pytest.raises(TransportProviderError) as exc_json:
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "malformed json 200"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format=None,
                )
            assert exc_json.value.status_code == 200
            assert secret not in str(exc_json.value)
            formatted_tb = "".join(
                traceback.format_exception(
                    type(exc_json.value), exc_json.value, exc_json.value.__traceback__
                )
            )
            assert secret not in formatted_tb

            # 3-5. HTTP 200 JSON null / array / string -> RawLLMOutcome(provider_error=...).
            for label in ("null", "array", "string"):
                out_non_obj = await transport.invoke(
                    target,
                    [{"role": "user", "content": f"json {label}"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format=None,
                )
                assert out_non_obj.provider_error is not None
                assert secret not in out_non_obj.provider_error

            # 6. HTTP 200 JSON object with non-list choices & non-object usage -> provider_error.
            out_bad_fields = await transport.invoke(
                target,
                [{"role": "user", "content": "bad fields"}],
                max_tokens=64,
                temperature=0.0,
                timeout_s=5.0,
                response_format=None,
            )
            assert out_bad_fields.provider_error is not None

            # 7. End-to-end LLMRouter failover across HTTP 200 HTML -> malformed JSON -> healthy.
            stub.reset()
            stub.enqueue(
                StubResponse(
                    status_code=200,
                    text_body="<html><body>502 Bad Gateway</body></html>",
                    headers={"Content-Type": "text/html"},
                )
            )
            stub.enqueue(
                StubResponse(
                    status_code=200,
                    text_body="{truncated malformed json",
                    headers={"Content-Type": "application/json"},
                )
            )
            stub.enqueue_completion('{"answer": "recovered-from-bad-200"}')

            primary = _make_target(stub.base_url, name="primary-html", api_key=secret)
            secondary = _make_target(stub.base_url, name="secondary-bad-json", api_key=secret)
            tertiary = _make_target(stub.base_url, name="tertiary-ok", api_key=secret)
            router = LLMRouter(
                RouterConfig(chains={"analyst": [primary, secondary, tertiary]}),
                transport=transport,
            )
            res = await router.complete_structured(
                role="analyst",
                messages=[{"role": "user", "content": "recover"}],
                response_model=_SampleReply,
                budget_key="src_http200_non_json_failover",
            )
            assert res.parsed == _SampleReply(answer="recovered-from-bad-200")
            assert res.target_name == "tertiary-ok"
            assert [a.status for a in res.attempts] == ["provider_error", "provider_error", "ok"]
            assert [a.http_status for a in res.attempts] == [200, 200, 200]
