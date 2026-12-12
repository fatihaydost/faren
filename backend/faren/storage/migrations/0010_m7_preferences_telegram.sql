-- M7 Dual-Loop Preference Learning Rules & Opaque Telegram Callback Tokens.
-- All timestamps use canonical 27-char fixed-width UTC (YYYY-MM-DDTHH:MM:SS.ffffffZ)
-- and ULID IDs are lexicographically time-sortable.
-- No existing tables are rebuilt; all additions are strictly additive.

-- Deterministic $0 preference rules (user-authored or distilled from feedback).
CREATE TABLE IF NOT EXISTS preference_rules (
    rule_id TEXT PRIMARY KEY,
    scope_radar_id TEXT DEFAULT NULL REFERENCES radars(radar_id) ON DELETE SET NULL,
    source_id TEXT DEFAULT NULL REFERENCES sources(source_id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (kind IN ('boost', 'mute', 'keyword_filter')),
    pattern TEXT NOT NULL CHECK (length(trim(pattern)) > 0),
    field_name TEXT DEFAULT NULL CHECK (field_name IS NULL OR length(trim(field_name)) > 0),
    weight REAL NOT NULL DEFAULT 0.35 CHECK (weight >= 0.0 AND weight <= 1.0),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    origin TEXT NOT NULL DEFAULT 'user' CHECK (origin IN ('user', 'distilled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_preference_rules_enabled_scope
    ON preference_rules (enabled, scope_radar_id, source_id, created_at DESC);

-- Opaque <= 64-byte callback tokens backing Telegram inline 👍/👎 buttons.
-- 30-day TTL pruned on startup.
CREATE TABLE IF NOT EXISTS telegram_callback_tokens (
    token TEXT PRIMARY KEY,
    alert_id TEXT DEFAULT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
    brief_id TEXT DEFAULT NULL REFERENCES radar_briefs(brief_id) ON DELETE SET NULL,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    record_key TEXT NOT NULL CHECK (length(trim(record_key)) > 0),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_telegram_callback_tokens_expires
    ON telegram_callback_tokens (expires_at ASC);
