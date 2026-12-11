-- M3 multi-source Radars, change-triggered Analyst briefs, host-templated Web alerts,
-- user feedback, and per-source scheduling / notify_on_gone columns.
-- Uses native SQLite CREATE TABLE + ALTER TABLE ADD COLUMN with foreign_keys = ON.

CREATE TABLE IF NOT EXISTS radars (
    radar_id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

ALTER TABLE sources ADD COLUMN radar_id TEXT DEFAULT NULL REFERENCES radars(radar_id) ON DELETE SET NULL;
ALTER TABLE sources ADD COLUMN schedule_enabled INTEGER NOT NULL DEFAULT 0 CHECK (schedule_enabled IN (0, 1));
ALTER TABLE sources ADD COLUMN schedule_interval_s INTEGER NOT NULL DEFAULT 1800 CHECK (schedule_interval_s >= 60 AND schedule_interval_s <= 86400);
ALTER TABLE sources ADD COLUMN next_run_at TEXT DEFAULT NULL;
ALTER TABLE sources ADD COLUMN consecutive_fetch_errors INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_fetch_errors >= 0);
ALTER TABLE sources ADD COLUMN notify_on_gone INTEGER NOT NULL DEFAULT 0 CHECK (notify_on_gone IN (0, 1));

CREATE TABLE IF NOT EXISTS radar_briefs (
    brief_id TEXT PRIMARY KEY,
    radar_id TEXT REFERENCES radars(radar_id) ON DELETE CASCADE,
    source_id TEXT REFERENCES sources(source_id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    headline TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    items_json TEXT NOT NULL DEFAULT '[]',
    source_ids_json TEXT NOT NULL DEFAULT '[]',
    change_event_ids_json TEXT NOT NULL DEFAULT '[]',
    analyst_model TEXT,
    llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'ok', 'fallback_host')),
    created_at TEXT NOT NULL,
    CHECK (radar_id IS NOT NULL OR source_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    brief_id TEXT REFERENCES radar_briefs(brief_id) ON DELETE CASCADE,
    radar_id TEXT REFERENCES radars(radar_id) ON DELETE CASCADE,
    source_id TEXT REFERENCES sources(source_id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
    severity TEXT NOT NULL CHECK (severity IN ('high', 'medium', 'low')),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    body TEXT NOT NULL CHECK (length(trim(body)) > 0),
    links_json TEXT NOT NULL DEFAULT '[]',
    probation_badge TEXT DEFAULT NULL,
    read_at TEXT DEFAULT NULL,
    created_at TEXT NOT NULL,
    CHECK (radar_id IS NOT NULL OR source_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS feedback (
    feedback_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    record_key TEXT NOT NULL,
    event_id TEXT DEFAULT NULL REFERENCES change_events(event_id) ON DELETE SET NULL,
    brief_id TEXT DEFAULT NULL REFERENCES radar_briefs(brief_id) ON DELETE SET NULL,
    vote TEXT NOT NULL CHECK (vote IN ('up', 'down')),
    note TEXT DEFAULT NULL CHECK (note IS NULL OR length(note) <= 280),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (source_id, record_key)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_radar_briefs_unique_run
    ON radar_briefs (run_id)
    WHERE run_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_sources_due_schedule
    ON sources (next_run_at)
    WHERE schedule_enabled = 1;

CREATE INDEX IF NOT EXISTS idx_sources_radar_id
    ON sources (radar_id);

CREATE INDEX IF NOT EXISTS idx_radar_briefs_radar_created
    ON radar_briefs (radar_id, created_at DESC, brief_id DESC);

CREATE INDEX IF NOT EXISTS idx_radar_briefs_source_created
    ON radar_briefs (source_id, created_at DESC, brief_id DESC);

CREATE INDEX IF NOT EXISTS idx_radar_briefs_pending
    ON radar_briefs (status, created_at ASC)
    WHERE status = 'pending';

CREATE INDEX IF NOT EXISTS idx_alerts_unread_created
    ON alerts (read_at, created_at DESC, alert_id DESC);

CREATE INDEX IF NOT EXISTS idx_alerts_radar_created
    ON alerts (radar_id, created_at DESC, alert_id DESC);

CREATE INDEX IF NOT EXISTS idx_feedback_source_updated
    ON feedback (source_id, updated_at DESC);
