"""Host-templated Web (M3) and Telegram (M7) notification builders and URL sanitizers."""

from faren.notify.templates import (
    MAX_ALERT_LINK_LABEL_LENGTH,
    MAX_ALERT_LINKS,
    MAX_HEADLINE_LENGTH,
    MAX_RECORD_DISPLAY_TITLE_LENGTH,
    build_fallback_host_brief,
    extract_record_display_title,
    extract_verified_record_url,
    render_web_alert_from_brief,
    strip_url_like_text,
)

__all__ = [
    "MAX_ALERT_LINK_LABEL_LENGTH",
    "MAX_ALERT_LINKS",
    "MAX_HEADLINE_LENGTH",
    "MAX_RECORD_DISPLAY_TITLE_LENGTH",
    "build_fallback_host_brief",
    "extract_record_display_title",
    "extract_verified_record_url",
    "render_web_alert_from_brief",
    "strip_url_like_text",
]
