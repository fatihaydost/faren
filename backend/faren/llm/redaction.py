"""Secret redaction utilities and handler/log-record-factory filters for FarenAI LLM calls (b1)."""

from __future__ import annotations

import logging
import re
import threading
import traceback
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

REDACTED_TOKEN: str = "[REDACTED]"

_BEARER_TOKEN_RE: re.Pattern[str] = re.compile(
    r"(?i)\b(Bearer\s++)(?!\[REDACTED\](?=$|[\s'\"`,;}\])<>]))"
    r"(?:(?:\[REDACTED\])|[^\s'\"`,;}\])<>])++"
)
# Quoted JSON/dict repr forms (e.g. {"x-api-key": "secret"}, {'Authorization': 'Basic ...'}).
# Handles backslash-escaped characters (e.g. \" or \\), lone trailing backslashes, and
# unclosed/newline-terminated values in strict linear time using possessive quantifiers (n2).
_SECRET_HEADER_NAMES: str = (
    r"(?:authorization|proxy-authorization|x-api-key|api-key|x-auth-token|cookie|set-cookie)"
)
_SECRET_HEADER_QUOTED_RE: re.Pattern[str] = re.compile(
    rf"(?i)(?P<key>(?P<kq>['\"])[ \t]*+{_SECRET_HEADER_NAMES}[ \t]*+(?P=kq)"
    rf"|(?<![A-Za-z0-9_-]){_SECRET_HEADER_NAMES})"
    r"(?P<sep>\s*+[:=]\s*+)(?P<vq>['\"])"
    r"(?!(?:(?:Bearer|Basic)[ \t]++)?\[REDACTED\](?:(?P=vq)|[\r\n]|$))"
    r"(?P<scheme>(?:Bearer|Basic)[ \t]++)?"
    r"(?P<val>(?:\\[^\r\n]|(?!(?P=vq))[^\\\r\n]|\\(?=[\r\n]|$))++)"
    r"(?:(?P<close_vq>(?P=vq))|(?=[\r\n]|$))"
)
# Unquoted HTTP header / kv forms (e.g. Authorization: Basic ..., Cookie: ..., X-API-Key: ...).
_SECRET_HEADER_UNQUOTED_RE: re.Pattern[str] = re.compile(
    rf"(?i)(?<![A-Za-z0-9_-])(?P<prefix>{_SECRET_HEADER_NAMES}"
    r"\s*+[:=]\s*+"
    r"(?!(?:(?:Bearer|Basic)[ \t]++)?\[REDACTED\](?=$|[\s'\"`,;}\])<>]))"
    r"(?:(?:Bearer|Basic)[ \t]++)?)"
    r"(?:(?:\[REDACTED\])|[^\s'\"`,;}\])<>])++"
)
_PROVIDER_KEY_RE: re.Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9._-])"
    r"(?:sk-or-v1-[A-Za-z0-9._-]+|sk-or-[A-Za-z0-9._-]+|sk-proj-[A-Za-z0-9._-]+|sk-[A-Za-z0-9_-]{20,})"
)
_TELEGRAM_BOT_PATH_RE: re.Pattern[str] = re.compile(r"(?i)(/bot)\d{5,15}:[A-Za-z0-9_-]{20,}")

_FACTORY_LOCK = threading.Lock()
_ACTIVE_FACTORY_SECRETS: dict[int, tuple[str, ...]] = {}
_ACTIVE_FACTORY_PROVIDERS: dict[int, Callable[[], tuple[str, ...]]] = {}
_NEXT_FACTORY_TOKEN: int = 0
_ORIGINAL_LOG_RECORD_FACTORY: Callable[..., logging.LogRecord] | None = None
_INSTALLED_LOG_RECORD_FACTORY: Callable[..., logging.LogRecord] | None = None


class SecretRedactionRegistry:
    """Thread-safe live secret registry shared across log redaction and backend services (M5 C3)."""

    def __init__(self, initial_secrets: Iterable[str] = ()) -> None:
        self._lock = threading.Lock()
        self._secrets: set[str] = set(_normalize_secrets(initial_secrets))

    def add(self, secrets: Iterable[str]) -> None:
        """Register additional runtime secret values (e.g., created or rotated DB secrets)."""
        normalized = _normalize_secrets(secrets)
        if not normalized:
            return
        with self._lock:
            self._secrets.update(normalized)

    def add_one(self, secret: str) -> None:
        """Register a single runtime secret value."""
        self.add((secret,))

    def snapshot(self) -> tuple[str, ...]:
        """Return an immutable longest-first tuple of all registered secrets."""
        with self._lock:
            return tuple(sorted(self._secrets, key=len, reverse=True))


def _normalize_secrets(secrets: Iterable[str]) -> tuple[str, ...]:
    unique = {
        secret
        for secret in secrets
        if isinstance(secret, str) and secret.strip() != "" and secret != REDACTED_TOKEN
    }
    return tuple(sorted(unique, key=len, reverse=True))


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub explicit secrets, Bearer tokens, and OpenRouter/OpenAI key patterns from ``text``."""
    if not text:
        return text

    scrubbed = text
    sorted_secrets = _normalize_secrets(secrets)
    if sorted_secrets:
        # Include REDACTED_TOKEN in the longest-first alternation so repeated passes stay
        # idempotent even when a short secret (e.g. "RED", "ACT") is a substring of "[REDACTED]".
        alternation_tokens = sorted((REDACTED_TOKEN, *sorted_secrets), key=len, reverse=True)
        pattern = re.compile("|".join(re.escape(token) for token in alternation_tokens))
        scrubbed = pattern.sub(lambda _match: REDACTED_TOKEN, scrubbed)

    def _replace_quoted_secret(match: re.Match[str]) -> str:
        vq = match.group("vq")
        close_vq = match.group("close_vq") or ""
        scheme = match.group("scheme") or ""
        return f"{match.group('key')}{match.group('sep')}{vq}{scheme}{REDACTED_TOKEN}{close_vq}"

    scrubbed = _SECRET_HEADER_QUOTED_RE.sub(_replace_quoted_secret, scrubbed)
    scrubbed = _SECRET_HEADER_UNQUOTED_RE.sub(rf"\g<prefix>{REDACTED_TOKEN}", scrubbed)
    scrubbed = _BEARER_TOKEN_RE.sub(rf"\1{REDACTED_TOKEN}", scrubbed)
    scrubbed = _PROVIDER_KEY_RE.sub(REDACTED_TOKEN, scrubbed)
    scrubbed = _TELEGRAM_BOT_PATH_RE.sub(rf"\1{REDACTED_TOKEN}", scrubbed)
    return scrubbed


def _scrub_log_arg(value: object, secrets: Sequence[str]) -> object:
    """Redact one ``%``-format argument, keeping its type unless it carries a secret."""
    if isinstance(value, str):
        return redact_secrets(value, secrets)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    try:
        text = str(value)
    except Exception:
        return value
    scrubbed = redact_secrets(text, secrets)
    return value if scrubbed == text else scrubbed


def _scrub_log_args(args: object, secrets: Sequence[str]) -> object:
    if isinstance(args, tuple):
        return tuple(_scrub_log_arg(item, secrets) for item in args)
    if isinstance(args, Mapping):
        return {key: _scrub_log_arg(item, secrets) for key, item in args.items()}
    return args


def _scrub_log_record(record: logging.LogRecord, secrets: Sequence[str]) -> logging.LogRecord:
    """Scrub ``record.msg``, ``record.args``, ``record.exc_text``, and ``record.stack_info``.

    ``record.args`` keeps its shape when possible: formatters such as uvicorn's
    ``AccessFormatter`` unpack it positionally, so replacing it with ``None`` breaks every
    access log line. The pre-rendered message is used only when per-argument redaction is not
    enough (a secret split across the template and its arguments, or an unrenderable record).
    """
    try:
        rendered = record.getMessage()
    except Exception:
        rendered = str(record.msg)
    scrubbed_msg = redact_secrets(rendered, secrets)

    candidate_msg = redact_secrets(record.msg, secrets) if isinstance(record.msg, str) else None
    candidate_args = _scrub_log_args(record.args, secrets) if record.args else record.args
    kept_structure = False
    if candidate_msg is not None and record.args:
        try:
            recomposed = candidate_msg % candidate_args
        except Exception:
            recomposed = None
        if recomposed is not None and recomposed == scrubbed_msg:
            record.msg = candidate_msg
            record.args = candidate_args  # type: ignore[assignment]
            kept_structure = True
    if not kept_structure:
        record.msg = scrubbed_msg
        record.args = None
    if isinstance(getattr(record, "message", None), str):
        record.message = scrubbed_msg

    if record.exc_text:
        record.exc_text = redact_secrets(record.exc_text, secrets)
        record.exc_info = None
    elif record.exc_info and isinstance(record.exc_info, tuple) and record.exc_info[0] is not None:
        exc_type, exc_value, exc_tb = record.exc_info
        formatted_exc = "".join(traceback.format_exception(exc_type, exc_value, exc_tb)).rstrip(
            "\n"
        )
        record.exc_text = redact_secrets(formatted_exc, secrets)
        record.exc_info = None

    if isinstance(record.stack_info, str):
        record.stack_info = redact_secrets(record.stack_info, secrets)

    return record


class SecretRedactionFilter(logging.Filter):
    """Logging filter that scrubs secrets from log messages, args, and tracebacks in place."""

    def __init__(self, secrets: Iterable[str] = (), name: str = "") -> None:
        super().__init__(name)
        self._lock = threading.Lock()
        self._secrets: set[str] = set(_normalize_secrets(secrets))

    def add_secrets(self, secrets: Iterable[str]) -> None:
        """Register additional explicit secret strings for redaction."""
        normalized = _normalize_secrets(secrets)
        if not normalized:
            return
        with self._lock:
            self._secrets.update(normalized)

    def filter(self, record: logging.LogRecord) -> bool:
        """Scrub secrets from ``record`` and always allow the redacted record through."""
        with self._lock:
            snapshot = tuple(self._secrets)
        _scrub_log_record(record, snapshot)
        return True


def install_secret_redaction_on_handler(
    handler: logging.Handler,
    secrets: Iterable[str],
) -> SecretRedactionFilter:
    """Attach (or update) a ``SecretRedactionFilter`` on ``handler`` so child loggers are scrubbed.

    In Python's ``logging`` module, logger-level filters do not run for records propagated from
    child loggers (e.g. ``openai._base_client``, ``httpx._client``); attaching to the handler
    ensures every propagated record is redacted before formatting/output.
    """
    for existing in handler.filters:
        if isinstance(existing, SecretRedactionFilter):
            existing.add_secrets(secrets)
            return existing

    redaction_filter = SecretRedactionFilter(secrets)
    handler.addFilter(redaction_filter)
    return redaction_filter


def install_log_record_redaction(
    secrets: Iterable[str] = (),
    *,
    provider: Callable[[], tuple[str, ...]] | None = None,
) -> Callable[[], None]:
    """Wrap ``logging.setLogRecordFactory`` to scrub all ``LogRecord``s process-wide (b1, M5 C3).

    Supports both static ``secrets`` and a dynamic ``provider`` (e.g., ``SecretRedactionRegistry.snapshot``)
    so runtime-created/rotated DB secrets are immediately redacted from all process logs.
    """  # noqa: E501
    global _NEXT_FACTORY_TOKEN
    global _ORIGINAL_LOG_RECORD_FACTORY
    global _INSTALLED_LOG_RECORD_FACTORY

    normalized = _normalize_secrets(secrets)

    with _FACTORY_LOCK:
        token = _NEXT_FACTORY_TOKEN
        _NEXT_FACTORY_TOKEN += 1
        _ACTIVE_FACTORY_SECRETS[token] = normalized
        if provider is not None:
            _ACTIVE_FACTORY_PROVIDERS[token] = provider

        current_factory = logging.getLogRecordFactory()
        if (
            _INSTALLED_LOG_RECORD_FACTORY is None
            or current_factory is not _INSTALLED_LOG_RECORD_FACTORY
        ):
            base_factory = current_factory
            _ORIGINAL_LOG_RECORD_FACTORY = base_factory

            def _redacting_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
                record = base_factory(*args, **kwargs)
                with _FACTORY_LOCK:
                    all_secrets = [
                        secret
                        for secret_group in _ACTIVE_FACTORY_SECRETS.values()
                        for secret in secret_group
                    ]
                    providers = list(_ACTIVE_FACTORY_PROVIDERS.values())
                for prov in providers:
                    try:
                        all_secrets.extend(prov())
                    except Exception:
                        continue
                return _scrub_log_record(record, all_secrets)

            _INSTALLED_LOG_RECORD_FACTORY = _redacting_factory
            logging.setLogRecordFactory(_redacting_factory)

    def uninstall() -> None:
        global _ORIGINAL_LOG_RECORD_FACTORY
        global _INSTALLED_LOG_RECORD_FACTORY

        with _FACTORY_LOCK:
            _ACTIVE_FACTORY_SECRETS.pop(token, None)
            _ACTIVE_FACTORY_PROVIDERS.pop(token, None)
            if (
                not _ACTIVE_FACTORY_SECRETS
                and not _ACTIVE_FACTORY_PROVIDERS
                and _INSTALLED_LOG_RECORD_FACTORY is not None
            ):
                if (
                    logging.getLogRecordFactory() is _INSTALLED_LOG_RECORD_FACTORY
                    and _ORIGINAL_LOG_RECORD_FACTORY is not None
                ):
                    logging.setLogRecordFactory(_ORIGINAL_LOG_RECORD_FACTORY)
                _INSTALLED_LOG_RECORD_FACTORY = None
                _ORIGINAL_LOG_RECORD_FACTORY = None

    return uninstall


__all__ = [
    "REDACTED_TOKEN",
    "SecretRedactionFilter",
    "SecretRedactionRegistry",
    "install_log_record_redaction",
    "install_secret_redaction_on_handler",
    "redact_secrets",
]
