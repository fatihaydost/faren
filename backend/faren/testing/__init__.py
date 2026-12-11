"""Test-only helpers segregated outside production runtime packages."""

from faren.testing.fixture_app import (
    DEFAULT_TIMEOUT_DELAY_S,
    FIXTURE_LOOPBACK_HOSTS,
    HTML_FIXTURE_MODES,
    SSRF_REDIRECT_TARGET,
    VALID_FIXTURE_MODES,
    FixtureAnnouncement,
    FixtureMode,
    FixtureModeState,
    FixtureServerHandle,
    SSRFTrapHandle,
    create_fixture_app,
    render_fixture_html,
    render_fixture_pdf,
    render_spa_fixture_html,
    start_fixture_server,
    start_ssrf_trap_server,
)
from faren.testing.forbidden_llm import (
    FORBIDDEN_LLM_ERROR_MESSAGE,
    ForbiddenLLM,
)
from faren.testing.local_runner import (
    DEFAULT_MAX_STDERR_TAIL_CHARS,
    LocalExtractorCallable,
    LocalTestRunner,
    LogCallback,
)

__all__ = [
    "DEFAULT_MAX_STDERR_TAIL_CHARS",
    "DEFAULT_TIMEOUT_DELAY_S",
    "FIXTURE_LOOPBACK_HOSTS",
    "FORBIDDEN_LLM_ERROR_MESSAGE",
    "FixtureAnnouncement",
    "FixtureMode",
    "FixtureModeState",
    "FixtureServerHandle",
    "ForbiddenLLM",
    "HTML_FIXTURE_MODES",
    "LocalExtractorCallable",
    "LocalTestRunner",
    "LogCallback",
    "SSRFTrapHandle",
    "SSRF_REDIRECT_TARGET",
    "VALID_FIXTURE_MODES",
    "create_fixture_app",
    "render_fixture_html",
    "render_fixture_pdf",
    "render_spa_fixture_html",
    "start_fixture_server",
    "start_ssrf_trap_server",
]
