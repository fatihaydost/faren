"""Leaf untrusted-data delimiter escaping helper (zero internal faren dependencies, M7 C1)."""

from __future__ import annotations

import re

UNTRUSTED_START: str = "<<<UNTRUSTED_SNAPSHOT_DATA>>>"
UNTRUSTED_END: str = "<<<END_UNTRUSTED_SNAPSHOT_DATA>>>"
UNTRUSTED_FEEDBACK_START: str = "<<<UNTRUSTED_FEEDBACK_NOTES>>>"
UNTRUSTED_FEEDBACK_END: str = "<<<END_UNTRUSTED_FEEDBACK_NOTES>>>"

_ESCAPED_DELIMITER_TOKEN: str = "[ESCAPED_DELIMITER]"

# Bounded-quantifier O(N) pattern (zero unbounded backtracking / ReDoS):
# - Matches raw <<<...>>>, HTML entity &lt;&lt;&lt;...&gt;&gt;&gt;, lxml-mangled <...> / </...>,
#   whitespace/hyphen separator variants, and bare UNTRUSTED_SNAPSHOT_DATA /
#   UNTRUSTED_FEEDBACK_NOTES tokens (M7 C1).
# - Minimum match length is 21 chars ("UNTRUSTEDSNAPSHOTDATA") / 22 chars
#   ("UNTRUSTEDFEEDBACKNOTES"), strictly greater than len("[ESCAPED_DELIMITER]") == 19,
#   so escaping never expands text length and is idempotent.
_UNTRUSTED_DELIMITER_RE: re.Pattern[str] = re.compile(
    r"(?:(?:<<<|&lt;&lt;&lt;|</?)\s{0,8})?"
    r"(?:END[\s_-]{0,8})?"
    r"UNTRUSTED[\s_-]{0,8}(?:SNAPSHOT[\s_-]{0,8}DATA|FEEDBACK[\s_-]{0,8}NOTES)"
    r"(?:\s{0,8}(?:>>>|&gt;&gt;&gt;|>))?",
    re.IGNORECASE,
)


def escape_untrusted_delimiters(text: str) -> str:
    """Neutralize embedded untrusted-block delimiters so scraped/feedback text cannot break out."""
    return _UNTRUSTED_DELIMITER_RE.sub(_ESCAPED_DELIMITER_TOKEN, text)


__all__ = [
    "UNTRUSTED_END",
    "UNTRUSTED_FEEDBACK_END",
    "UNTRUSTED_FEEDBACK_START",
    "UNTRUSTED_START",
    "escape_untrusted_delimiters",
]
