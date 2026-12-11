"""Offline L2 cassette recorder/replayer implementing ``LLMTransport`` (A8, n5, Opus #16)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.llm.models import LLMRouterError, ModelTarget, ProviderKind
from faren.llm.redaction import REDACTED_TOKEN, redact_secrets
from faren.llm.router import (
    LLMTransport,
    RawLLMOutcome,
    TransportConnectionError,
    TransportError,
    TransportProviderError,
    TransportRateLimitError,
    TransportStatusError,
    TransportTimeoutError,
)
from faren.time import UtcDatetime, validate_utc_datetime

CASSETTE_SCHEMA_VERSION: Literal[1] = 1
CassetteMode = Literal["replay", "record"]

_FORBIDDEN_HEADER_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-auth-token",
    }
)
_AUTH_JSON_KEY_RE: re.Pattern[str] = re.compile(
    r'(?i)"\s*(?:authorization|proxy-authorization|x-api-key|api-key|x-auth-token)\s*"\s*:'
)
_AUTH_HEADER_RE: re.Pattern[str] = re.compile(
    r"(?i)\b(?:authorization|proxy-authorization)\s*:\s*"
    r"(?:(?:bearer|basic)\s+)?(?:\[REDACTED\]|[^\s'\"`,;}\])<>\\]+)"
)
_SECRET_CUSTOM_HEADER_RE: re.Pattern[str] = re.compile(
    r"(?i)\b(?:x-api-key|x-auth-token)\s*[:=]\s*['\"]?"
    r"(?!\[REDACTED\](?=$|[\s'\"`,;}\])<>\\]))[^\s'\"`,;}\])<>\\]+"
)
_UNREDACTED_BEARER_RE: re.Pattern[str] = re.compile(
    r"(?i)\bBearer\s+(?!\[REDACTED\](?=$|[\s'\"`,;}\])<>\\]))[^\s'\"`,;}\])<>\\]+"
)
_UNREDACTED_BASIC_HEADER_RE: re.Pattern[str] = re.compile(
    r"(?i)\b(?:authorization|proxy-authorization)['\"]?\s*[:=]\s*['\"]?"
    r"Basic\s+(?!\[REDACTED\](?=$|[\s'\"`,;}\])<>\\]))[^\s'\"`,;}\])<>\\]+"
)
# Quoted / dict-repr / embedded-JSON secret header values inside decoded JSON strings (n1, n2).
# Uses possessive quantifiers to stay strictly linear-time on unclosed/newline inputs.
_UNREDACTED_QUOTED_SECRET_HEADER_RE: re.Pattern[str] = re.compile(
    r"(?i)(?:(?P<kq>['\"])[ \t]*+"
    r"(?:authorization|proxy-authorization|x-api-key|api-key|x-auth-token)[ \t]*+(?P=kq)"
    r"|(?<![A-Za-z0-9_-])(?:authorization|proxy-authorization|x-api-key|api-key|x-auth-token))"
    r"\s*+[:=]\s*+(?P<vq>['\"])"
    r"(?!(?:(?:Bearer|Basic)[ \t]++)?\[REDACTED\](?:(?P=vq)|[\r\n]|$))"
    r"(?:(?:Bearer|Basic)[ \t]++)?"
    r"(?:\\[^\r\n]|(?!(?P=vq))[^\\\r\n]|\\(?=[\r\n]|$))++"
    r"(?:(?P=vq)|(?=[\r\n]|$))"
)
# Unquoted secret header / kv assignments inside decoded JSON strings (n1).
# Bare 'api-key' requires '=' so benign prose like "the api-key: field is shown" stays allowed.
_UNREDACTED_CUSTOM_HEADER_DECODED_RE: re.Pattern[str] = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])(?:"
    r"(?:x-api-key|x-auth-token)\s*+[:=]"
    r"|(?:api-key|authorization|proxy-authorization)\s*+="
    r")\s*+['\"]?"
    r"(?!(?:(?:Bearer|Basic)[ \t]++)?\[REDACTED\](?=$|[\s'\"`,;}\])<>]))"
    r"(?:(?:Bearer|Basic)[ \t]++)?[^\s'\"`,;}\])<>]++"
)
_UNREDACTED_BEARER_DECODED_RE: re.Pattern[str] = re.compile(
    r"(?i)\bBearer\s++(?!\[REDACTED\](?=$|[\s'\"`,;}\])<>]))[^\s'\"`,;}\])<>]++"
)
_UNREDACTED_BASIC_HEADER_DECODED_RE: re.Pattern[str] = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])(?:authorization|proxy-authorization)['\"]?\s*+[:=]\s*+['\"]?"
    r"Basic\s++(?!\[REDACTED\](?=$|[\s'\"`,;}\])<>]))[^\s'\"`,;}\])<>]++"
)
_REDACTED_EMBEDDED_HEADER_VALUE_RE: re.Pattern[str] = re.compile(
    r"(?i:(?:(?:Bearer|Basic)[ \t]++)?\[REDACTED\])"
)
_PROVIDER_KEY_RE: re.Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9._-])"
    r"(?:sk-or-v1-[A-Za-z0-9._-]+|sk-or-[A-Za-z0-9._-]+|sk-proj-[A-Za-z0-9._-]+|sk-[A-Za-z0-9_-]{20,})"
)


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _reject_bool_and_non_finite(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numeric field must be finite")
    return value


def _collect_secrets(
    *,
    target: ModelTarget | None = None,
    extra_secrets: Iterable[str] = (),
) -> tuple[str, ...]:
    raw_items: list[str] = []
    if target is not None:
        raw_key = target.api_key.get_secret_value()
        if raw_key:
            raw_items.append(raw_key)
    for item in extra_secrets:
        if isinstance(item, str) and item:
            raw_items.append(item)

    expanded: set[str] = set()
    for secret in raw_items:
        stripped = secret.strip()
        if not stripped or stripped == REDACTED_TOKEN:
            continue
        expanded.add(secret)
        expanded.add(stripped)
        parts = stripped.split(None, 1)
        if len(parts) == 2 and parts[0].lower() in {"bearer", "basic"}:
            token = parts[1].strip()
            if token and token != REDACTED_TOKEN:
                expanded.add(token)
    return tuple(sorted(expanded, key=len, reverse=True))


def _scrub_text(text: str, secrets: Sequence[str]) -> str:
    if not text:
        return text
    scrubbed = redact_secrets(text, secrets)
    return _AUTH_HEADER_RE.sub(REDACTED_TOKEN, scrubbed)


def _scrub_json_value(value: Any, secrets: Sequence[str]) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite float value is not allowed in cassette JSON payload")
        return 0.0 if value == 0.0 else value
    if isinstance(value, str):
        return _scrub_text(value, secrets)
    if isinstance(value, Mapping):
        scrubbed_dict: dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            key_str = str(raw_key)
            if key_str.strip().lower() in _FORBIDDEN_HEADER_KEYS:
                continue
            scrubbed_key = _scrub_text(key_str, secrets)
            scrubbed_dict[scrubbed_key] = _scrub_json_value(raw_val, secrets)
        return scrubbed_dict
    if isinstance(value, (list, tuple)):
        return [_scrub_json_value(item, secrets) for item in value]
    raise TypeError(f"Unsupported non-JSON value in cassette payload: {type(value).__name__}")


_MAX_EMBEDDED_JSON_DEPTH: int = 3


def _is_safe_embedded_header_value(value: Any) -> bool:
    if value is None or value == "":
        return True
    return (
        isinstance(value, str) and _REDACTED_EMBEDDED_HEADER_VALUE_RE.fullmatch(value) is not None
    )


def _assert_embedded_json_strings_safe(
    value: Any,
    explicit_secrets: Sequence[str],
    *,
    _depth: int,
) -> None:
    if isinstance(value, str):
        _assert_decoded_text_safe(value, explicit_secrets, _depth=_depth)
    elif isinstance(value, dict):
        for key, child in value.items():
            if isinstance(key, str):
                if (
                    key.strip().lower() in _FORBIDDEN_HEADER_KEYS
                    and not _is_safe_embedded_header_value(child)
                ):
                    raise ValueError(
                        f"Refusing to persist cassette: unredacted secret header key {key!r} "
                        "detected in embedded JSON"
                    )
                _assert_decoded_text_safe(key, explicit_secrets, _depth=_depth)
            _assert_embedded_json_strings_safe(child, explicit_secrets, _depth=_depth)
    elif isinstance(value, list):
        for item in value:
            _assert_embedded_json_strings_safe(item, explicit_secrets, _depth=_depth)


def _assert_decoded_text_safe(
    text: str,
    explicit_secrets: Sequence[str],
    *,
    _depth: int = 0,
) -> None:
    for secret in explicit_secrets:
        if secret in text:
            raise ValueError(
                "Refusing to persist cassette: raw secret value detected in serialized JSON"
            )
    if _AUTH_HEADER_RE.search(text) is not None:
        raise ValueError("Refusing to persist cassette: secret header value detected in JSON")
    if _UNREDACTED_QUOTED_SECRET_HEADER_RE.search(text) is not None:
        raise ValueError(
            "Refusing to persist cassette: unredacted quoted secret header value detected in JSON"
        )
    if _UNREDACTED_CUSTOM_HEADER_DECODED_RE.search(text) is not None:
        raise ValueError(
            "Refusing to persist cassette: unredacted secret header value detected in JSON"
        )
    if _UNREDACTED_BEARER_DECODED_RE.search(text) is not None:
        raise ValueError(
            "Refusing to persist cassette: unredacted Bearer token detected in serialized JSON"
        )
    if _UNREDACTED_BASIC_HEADER_DECODED_RE.search(text) is not None:
        raise ValueError(
            "Refusing to persist cassette: unredacted Basic auth header detected in serialized JSON"
        )
    if _PROVIDER_KEY_RE.search(text) is not None:
        raise ValueError(
            "Refusing to persist cassette: raw provider API key pattern detected in JSON"
        )

    if _depth < _MAX_EMBEDDED_JSON_DEPTH:
        stripped = text.strip()
        if stripped and stripped[0] in '{["':
            try:
                embedded: Any = json.loads(stripped)
            except (json.JSONDecodeError, ValueError, RecursionError):
                embedded = None
            if embedded is not None:
                _assert_embedded_json_strings_safe(
                    embedded,
                    explicit_secrets,
                    _depth=_depth + 1,
                )


def _assert_parsed_json_safe(value: Any, explicit_secrets: Sequence[str]) -> None:
    if isinstance(value, str):
        _assert_decoded_text_safe(value, explicit_secrets)
    elif isinstance(value, dict):
        for key, child in value.items():
            if isinstance(key, str):
                if key.strip().lower() in _FORBIDDEN_HEADER_KEYS:
                    raise ValueError(
                        f"Refusing to persist cassette: secret header key {key!r} detected in JSON"
                    )
                _assert_decoded_text_safe(key, explicit_secrets)
            _assert_parsed_json_safe(child, explicit_secrets)
    elif isinstance(value, list):
        for item in value:
            _assert_parsed_json_safe(item, explicit_secrets)


def assert_cassette_json_safe(serialized_json: str, *, secrets: Iterable[str] = ()) -> None:
    """Assert that serialized cassette JSON contains zero secret headers or raw secrets."""
    explicit_secrets = _collect_secrets(extra_secrets=secrets)
    for secret in explicit_secrets:
        if secret in serialized_json:
            raise ValueError(
                "Refusing to persist cassette: raw secret value detected in serialized JSON"
            )

    if _AUTH_JSON_KEY_RE.search(serialized_json) is not None:
        raise ValueError(
            "Refusing to persist cassette: secret header key ('Authorization'/API key) "
            "detected in serialized JSON"
        )
    if _AUTH_HEADER_RE.search(serialized_json) is not None:
        raise ValueError("Refusing to persist cassette: secret header value detected in JSON")
    if _SECRET_CUSTOM_HEADER_RE.search(serialized_json) is not None:
        raise ValueError(
            "Refusing to persist cassette: unredacted secret header value detected in JSON"
        )
    if _UNREDACTED_BEARER_RE.search(serialized_json) is not None:
        raise ValueError(
            "Refusing to persist cassette: unredacted Bearer token detected in serialized JSON"
        )
    if _UNREDACTED_BASIC_HEADER_RE.search(serialized_json) is not None:
        raise ValueError(
            "Refusing to persist cassette: unredacted Basic auth header detected in serialized JSON"
        )
    if _PROVIDER_KEY_RE.search(serialized_json) is not None:
        raise ValueError(
            "Refusing to persist cassette: raw provider API key pattern detected in JSON"
        )

    parsed: Any = json.loads(serialized_json)
    _assert_parsed_json_safe(parsed, explicit_secrets)


class CassetteMissError(LLMRouterError):
    """Raised immediately on replay miss; replay mode never falls back to live network (n5)."""

    def __init__(
        self,
        message: str | None = None,
        *,
        request_fingerprint: str = "",
        cassette_path: Path | None = None,
        model: str | None = None,
    ) -> None:
        self.request_fingerprint = request_fingerprint
        self.cassette_path = cassette_path
        self.model = model
        if message is not None:
            detail = message
        else:
            meta_parts: list[str] = []
            if model:
                meta_parts.append(f"model={model!r}")
            if cassette_path is not None:
                meta_parts.append(f"cassette={cassette_path}")
            suffix = f" ({', '.join(meta_parts)})" if meta_parts else ""
            detail = f"Cassette replay miss for fingerprint {request_fingerprint!r}{suffix}"
        super().__init__(detail)


class CassetteHeader(BaseModel):
    """Metadata header stored at the top of every L2 cassette JSON file (A8)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = CASSETTE_SCHEMA_VERSION
    recorded_at: UtcDatetime
    model: str = Field(..., min_length=1)
    provider: ProviderKind
    command: str = Field(..., min_length=1)

    @field_validator("model", "command")
    @classmethod
    def _validate_non_blank_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")


class CassetteRecordedError(BaseModel):
    """Serialized ``TransportError`` metadata captured during cassette recording."""

    model_config = ConfigDict(extra="forbid")

    error_type: str = Field(..., min_length=1)
    message: str
    status_code: int | None = Field(default=None, ge=100, le=599)
    retry_after_s: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)

    @field_validator("error_type")
    @classmethod
    def _validate_error_type(cls, value: str) -> str:
        return _require_non_blank(value, "error_type")

    @field_validator("status_code", "retry_after_s", mode="before")
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class CassetteEntry(BaseModel):
    """Single normalized request and recorded ``RawLLMOutcome`` or ``TransportError`` entry."""

    model_config = ConfigDict(extra="forbid")

    request_fingerprint: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    normalized_request: dict[str, Any]
    response: RawLLMOutcome | None = None
    error: CassetteRecordedError | None = None

    @model_validator(mode="after")
    def _validate_exactly_one_outcome(self) -> Self:
        has_response = self.response is not None
        has_error = self.error is not None
        if has_response == has_error:
            raise ValueError("CassetteEntry must set exactly one of 'response' or 'error'")
        return self


class CassetteFile(BaseModel):
    """Complete serialized L2 cassette file containing header metadata and recorded entries."""

    model_config = ConfigDict(extra="forbid")

    header: CassetteHeader
    entries: list[CassetteEntry] = Field(default_factory=list)


def build_normalized_request(
    target: ModelTarget,
    messages: Sequence[Mapping[str, str]],
    *,
    max_tokens: int,
    temperature: float,
    response_format: Mapping[str, Any] | None,
    secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """Build the secret-free, canonical request dict hashed for cassette fingerprinting.

    Includes strictly ``model``, ``messages``, ``max_tokens``, ``temperature``,
    ``response_format``, and ``extra_body``. Excludes API keys, ``Authorization`` headers,
    ``base_url``, ``timeout_s``, and volatile timestamps.
    """
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
        raise ValueError("max_tokens must be an integer >= 1")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        raise ValueError("temperature must be a finite number")
    normalized_temp = float(temperature)
    if not math.isfinite(normalized_temp):
        raise ValueError("temperature must be finite")
    if normalized_temp == 0.0:
        normalized_temp = 0.0

    all_secrets = _collect_secrets(target=target, extra_secrets=secrets)
    normalized_messages = [
        {
            _scrub_text(str(k), all_secrets): _scrub_text(str(v), all_secrets)
            for k, v in msg.items()
            if str(k).strip().lower() != "authorization"
        }
        for msg in messages
    ]
    normalized_response_format = (
        _scrub_json_value(dict(response_format), all_secrets)
        if response_format is not None
        else None
    )
    normalized_extra_body = (
        _scrub_json_value(dict(target.extra_body), all_secrets) if target.extra_body else {}
    )

    return {
        "model": _scrub_text(target.model, all_secrets),
        "messages": normalized_messages,
        "max_tokens": max_tokens,
        "temperature": normalized_temp,
        "response_format": normalized_response_format,
        "extra_body": normalized_extra_body,
    }


def compute_request_fingerprint(normalized_request: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 hex digest of ``normalized_request``."""
    canonical = json.dumps(
        normalized_request,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_cassette(cassette_path: str | Path) -> CassetteFile:
    """Load and strictly validate a ``CassetteFile`` from disk."""
    path = Path(cassette_path)
    raw = path.read_text(encoding="utf-8")
    return CassetteFile.model_validate_json(raw)


def _scrub_outcome(outcome: RawLLMOutcome, secrets: Sequence[str]) -> RawLLMOutcome:
    return RawLLMOutcome(
        text=_scrub_text(outcome.text, secrets),
        finish_reason=(
            _scrub_text(outcome.finish_reason, secrets)
            if outcome.finish_reason is not None
            else None
        ),
        prompt_tokens=outcome.prompt_tokens,
        completion_tokens=outcome.completion_tokens,
        total_tokens=outcome.total_tokens,
        reasoning_tokens=outcome.reasoning_tokens,
        provider_error=(
            _scrub_text(outcome.provider_error, secrets)
            if outcome.provider_error is not None
            else None
        ),
    )


def _serialize_transport_error(
    exc: TransportError,
    secrets: Sequence[str],
) -> CassetteRecordedError:
    scrubbed_message = _scrub_text(str(exc), secrets)
    raw_status = exc.status_code
    valid_status = raw_status if isinstance(raw_status, int) and 100 <= raw_status <= 599 else None
    retry_after_s: float | None = None
    if isinstance(exc, TransportStatusError):
        retry_after_s = exc.retry_after_s
    return CassetteRecordedError(
        error_type=type(exc).__name__,
        message=scrubbed_message,
        status_code=valid_status,
        retry_after_s=retry_after_s,
    )


def _reconstruct_transport_error(recorded: CassetteRecordedError) -> TransportError:
    err_type = recorded.error_type
    if err_type == "TransportRateLimitError":
        return TransportRateLimitError(
            recorded.message,
            status_code=recorded.status_code if recorded.status_code is not None else 429,
            retry_after_s=recorded.retry_after_s,
        )
    if err_type == "TransportStatusError":
        return TransportStatusError(
            recorded.status_code if recorded.status_code is not None else 500,
            recorded.message,
            retry_after_s=recorded.retry_after_s,
        )
    if err_type == "TransportTimeoutError":
        return TransportTimeoutError(recorded.message)
    if err_type == "TransportConnectionError":
        return TransportConnectionError(recorded.message)
    if err_type == "TransportProviderError":
        return TransportProviderError(recorded.message, status_code=recorded.status_code)
    return TransportError(recorded.message, status_code=recorded.status_code)


def _atomic_write_json(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            with suppress(OSError):
                tmp_path.unlink()
        raise


def _default_command() -> str:
    joined = " ".join(part for part in sys.argv if part).strip()
    return joined or "faren-cassette-record"


class CassetteTransport:
    """Deterministic L2 cassette recorder/replayer implementing ``LLMTransport`` (A8, n5).

    - In ``"replay"`` mode (default): computes canonical ``request_fingerprint``, serves recorded
      ``RawLLMOutcome`` or re-raises recorded ``TransportError`` in FIFO order per fingerprint.
      On ANY miss (missing file, unknown fingerprint, or exhausted queue), raises
      ``CassetteMissError`` immediately and NEVER invokes ``inner_transport`` or the network.
    - In ``"record"`` mode: requires ``inner_transport``, delegates each call, scrubs secrets from
      request/response/error payloads, asserts serialized JSON contains zero ``Authorization``
      headers and zero raw secrets, and writes atomically to ``cassette_path``.
    """

    def __init__(
        self,
        cassette_path: str | Path,
        *,
        mode: CassetteMode = "replay",
        inner_transport: LLMTransport | None = None,
        command: str | None = None,
        extra_secrets: Iterable[str] = (),
        now_fn: Callable[[], datetime] | None = None,
        allow_playback_repeats: bool = False,
    ) -> None:
        if mode not in ("replay", "record"):
            raise ValueError(f"mode must be 'replay' or 'record', got {mode!r}")
        if mode == "record" and inner_transport is None:
            raise ValueError(
                "CassetteTransport in 'record' mode requires a non-None inner_transport"
            )
        if command is not None and not command.strip():
            raise ValueError("command must not be empty or whitespace-only")

        self._cassette_path: Path = Path(cassette_path)
        self._mode: CassetteMode = mode
        self._inner_transport: LLMTransport | None = inner_transport
        self._command: str = command if command is not None else _default_command()
        self._extra_secrets: tuple[str, ...] = _collect_secrets(extra_secrets=extra_secrets)
        self._now_fn: Callable[[], datetime] = (
            now_fn if now_fn is not None else (lambda: datetime.now(UTC))
        )
        self._allow_playback_repeats: bool = allow_playback_repeats

        self._record_lock = asyncio.Lock()
        self._session_secrets: set[str] = set(self._extra_secrets)
        self._header: CassetteHeader | None = None
        self._recorded_entries: list[CassetteEntry] = []

        self._cassette: CassetteFile | None = None
        self._replay_queues: dict[str, deque[CassetteEntry]] = {}
        if self._mode == "replay" and self._cassette_path.exists():
            self._load_replay_cassette()

    @property
    def cassette_path(self) -> Path:
        """Return the filesystem path of the backing cassette JSON file."""
        return self._cassette_path

    @property
    def mode(self) -> CassetteMode:
        """Return the active transport mode (``'replay'`` or ``'record'``)."""
        return self._mode

    @property
    def cassette(self) -> CassetteFile | None:
        """Return the loaded or most recently persisted ``CassetteFile``, if available."""
        return self._cassette

    def _load_replay_cassette(self) -> None:
        loaded = load_cassette(self._cassette_path)
        queues: dict[str, deque[CassetteEntry]] = {}
        for entry in loaded.entries:
            queues.setdefault(entry.request_fingerprint, deque()).append(entry)
        self._cassette = loaded
        self._replay_queues = queues

    async def invoke(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float,
        timeout_s: float,
        response_format: dict[str, Any] | None,
    ) -> RawLLMOutcome:
        """Replay from cassette or record through ``inner_transport`` depending on ``mode``."""
        all_secrets = _collect_secrets(target=target, extra_secrets=self._extra_secrets)
        normalized_request = build_normalized_request(
            target,
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            response_format=response_format,
            secrets=all_secrets,
        )
        fingerprint = compute_request_fingerprint(normalized_request)

        if self._mode == "replay":
            return self._replay_lookup(
                fingerprint=fingerprint,
                model=_scrub_text(target.model, all_secrets),
                secrets=all_secrets,
            )

        return await self._record_invocation(
            target=target,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_s=timeout_s,
            response_format=response_format,
            normalized_request=normalized_request,
            fingerprint=fingerprint,
            secrets=all_secrets,
        )

    def _replay_lookup(
        self,
        *,
        fingerprint: str,
        model: str,
        secrets: Sequence[str],
    ) -> RawLLMOutcome:
        if self._cassette is None and self._cassette_path.exists():
            self._load_replay_cassette()

        if self._cassette is None:
            msg = _scrub_text(
                f"Cassette file not found for offline replay: {self._cassette_path}",
                secrets,
            )
            raise CassetteMissError(
                msg,
                request_fingerprint=fingerprint,
                cassette_path=self._cassette_path,
                model=model,
            )

        queue = self._replay_queues.get(fingerprint)
        if not queue:
            msg = _scrub_text(
                f"Cassette replay miss for fingerprint {fingerprint!r} "
                f"(model={model!r}, cassette={self._cassette_path})",
                secrets,
            )
            raise CassetteMissError(
                msg,
                request_fingerprint=fingerprint,
                cassette_path=self._cassette_path,
                model=model,
            )

        entry = queue[0] if (self._allow_playback_repeats and len(queue) == 1) else queue.popleft()
        if entry.error is not None:
            raise _reconstruct_transport_error(entry.error)
        if entry.response is None:
            raise RuntimeError("Cassette entry has neither error nor response payload")
        return entry.response.model_copy(deep=True)

    async def _record_invocation(
        self,
        *,
        target: ModelTarget,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
        timeout_s: float,
        response_format: dict[str, Any] | None,
        normalized_request: dict[str, Any],
        fingerprint: str,
        secrets: Sequence[str],
    ) -> RawLLMOutcome:
        if self._inner_transport is None:
            raise RuntimeError("CassetteTransport cannot record without an inner_transport")
        scrubbed_outcome: RawLLMOutcome | None = None
        recorded_error: CassetteRecordedError | None = None

        try:
            raw_outcome = await self._inner_transport.invoke(
                target,
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
                timeout_s=timeout_s,
                response_format=response_format,
            )
            scrubbed_outcome = _scrub_outcome(raw_outcome, secrets)
        except TransportError as exc:
            recorded_error = _serialize_transport_error(exc, secrets)

        entry = CassetteEntry(
            request_fingerprint=fingerprint,
            normalized_request=normalized_request,
            response=scrubbed_outcome,
            error=recorded_error,
        )

        await self._persist_entry(
            entry=entry,
            target=target,
            is_success=(scrubbed_outcome is not None),
            secrets=secrets,
        )

        if recorded_error is not None:
            raise _reconstruct_transport_error(recorded_error) from None
        if scrubbed_outcome is None:
            raise RuntimeError("Cassette recording completed with neither error nor outcome")
        return scrubbed_outcome

    async def _persist_entry(
        self,
        *,
        entry: CassetteEntry,
        target: ModelTarget,
        is_success: bool,
        secrets: Sequence[str],
    ) -> None:
        async with self._record_lock:
            combined_secrets = _collect_secrets(
                extra_secrets=(*self._session_secrets, *secrets),
            )
            scrubbed_model = _scrub_text(target.model, combined_secrets)
            scrubbed_command = _scrub_text(self._command, combined_secrets)
            if self._header is None:
                candidate_header = CassetteHeader(
                    schema_version=CASSETTE_SCHEMA_VERSION,
                    recorded_at=validate_utc_datetime(self._now_fn()),
                    model=scrubbed_model,
                    provider=target.provider,
                    command=scrubbed_command,
                )
            elif is_success:
                candidate_header = CassetteHeader(
                    schema_version=CASSETTE_SCHEMA_VERSION,
                    recorded_at=self._header.recorded_at,
                    model=scrubbed_model,
                    provider=target.provider,
                    command=self._header.command,
                )
            else:
                candidate_header = self._header

            candidate_entries = [*self._recorded_entries, entry]
            cassette_file = CassetteFile(header=candidate_header, entries=candidate_entries)
            serialized = cassette_file.model_dump_json(indent=2) + "\n"
            assert_cassette_json_safe(serialized, secrets=combined_secrets)
            _atomic_write_json(self._cassette_path, serialized)
            self._session_secrets.update(combined_secrets)
            self._header = candidate_header
            self._recorded_entries = candidate_entries
            self._cassette = cassette_file


__all__ = [
    "CASSETTE_SCHEMA_VERSION",
    "CassetteEntry",
    "CassetteFile",
    "CassetteHeader",
    "CassetteMissError",
    "CassetteMode",
    "CassetteRecordedError",
    "CassetteTransport",
    "assert_cassette_json_safe",
    "build_normalized_request",
    "compute_request_fingerprint",
    "load_cassette",
]
