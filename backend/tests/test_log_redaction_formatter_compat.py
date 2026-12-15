"""Log redaction must keep ``record.args`` usable for formatters that unpack it (uvicorn access)."""

from __future__ import annotations

import io
import logging

from uvicorn.logging import AccessFormatter

from faren.llm.redaction import SecretRedactionFilter, install_log_record_redaction

SECRET = "sk-or-v1-" + "a" * 40


def _access_record(path: str) -> logging.LogRecord:
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:5000", "GET", path, "1.1", 200),
        exc_info=None,
    )


def _format_through_handler(record: logging.LogRecord) -> tuple[str, str]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s'))
    handler.addFilter(SecretRedactionFilter([SECRET]))
    errors = io.StringIO()
    original_raise = logging.raiseExceptions
    logging.raiseExceptions = True
    try:
        import sys

        original_stderr = sys.stderr
        sys.stderr = errors
        try:
            handler.handle(record)
        finally:
            sys.stderr = original_stderr
    finally:
        logging.raiseExceptions = original_raise
    return stream.getvalue(), errors.getvalue()


def test_access_log_formats_without_error_after_filter() -> None:
    output, errors = _format_through_handler(_access_record("/api/health"))
    assert errors == ""
    assert '127.0.0.1:5000 - "GET /api/health HTTP/1.1" 200' in output


def test_access_log_args_are_redacted_in_place() -> None:
    output, errors = _format_through_handler(_access_record(f"/api/x?key={SECRET}"))
    assert errors == ""
    assert SECRET not in output
    assert "GET /api/x?key=" in output


def test_record_factory_keeps_args_tuple_for_access_logs() -> None:
    uninstall = install_log_record_redaction([SECRET])
    try:
        record = logging.getLogRecordFactory()(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:5000", "GET", f"/p?t={SECRET}", "1.1", 200),
            None,
        )
    finally:
        uninstall()
    assert isinstance(record.args, tuple)
    assert len(record.args) == 5
    assert SECRET not in record.getMessage()


def test_secret_split_across_msg_and_args_still_redacted() -> None:
    half = len(SECRET) // 2
    record = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "token=" + SECRET[:half] + "%s", (SECRET[half:],), None
    )
    SecretRedactionFilter([SECRET]).filter(record)
    assert SECRET not in record.getMessage()


def test_mapping_args_are_redacted() -> None:
    record = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "auth=%(auth)s n=%(n)d", ({"auth": SECRET, "n": 3},), None
    )
    SecretRedactionFilter([SECRET]).filter(record)
    message = record.getMessage()
    assert SECRET not in message
    assert "n=3" in message
