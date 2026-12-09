-- M1a core domain tables for single-source monitoring pipeline.
-- All timestamps are persisted in canonical 27-char fixed-width UTC
-- (YYYY-MM-DDTHH:MM:SS.ffffffZ) so lexicographic ordering matches chronology.
-- Note: is_stale is intentionally NOT stored; it is derived as health_state != 'healthy'.

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    active_spec_version INTEGER NOT NULL DEFAULT 1 CHECK (active_spec_version >= 1),
    graduation_state TEXT NOT NULL CHECK (
        graduation_state IN ('exploring', 'probation', 'scripted')
    ),
    health_state TEXT NOT NULL CHECK (
        health_state IN (
            'healthy',
            'suspect',
            'confirmed_drift',
            'repairing',
            'probation',
            'needs_attention'
        )
    ),
    baseline_established INTEGER NOT NULL DEFAULT 0 CHECK (baseline_established IN (0, 1)),
    consecutive_suspect_runs INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_suspect_runs >= 0),
    last_healthy_bundle_id TEXT,
    last_run_at TEXT,
    last_healthy_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_specs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK (version >= 1),
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (source_id, version)
);

CREATE TABLE IF NOT EXISTS snapshots (
    bundle_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    fetched_at TEXT NOT NULL,
    bundle_json TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1))
);

CREATE TABLE IF NOT EXISTS records (
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    record_key TEXT NOT NULL,
    data_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'gone')),
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY (source_id, record_key)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    spec_version INTEGER NOT NULL CHECK (spec_version >= 1),
    status TEXT NOT NULL CHECK (
        status IN (
            'running',
            'ok',
            'fetch_error',
            'extract_error',
            'quarantined',
            'needs_attention',
            'interrupted'
        )
    ),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms REAL CHECK (duration_ms IS NULL OR duration_ms >= 0),
    records_extracted INTEGER NOT NULL DEFAULT 0 CHECK (records_extracted >= 0),
    changes_detected INTEGER NOT NULL DEFAULT 0 CHECK (changes_detected >= 0),
    llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    health_metrics_json TEXT,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS change_events (
    event_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    record_key TEXT,
    kind TEXT NOT NULL CHECK (
        kind IN ('new', 'changed', 'gone', 'bulk_summary', 'incident')
    ),
    changed_fields_json TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT,
    quarantined INTEGER NOT NULL DEFAULT 0 CHECK (quarantined IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_source_fetched
    ON snapshots (source_id, fetched_at DESC, bundle_id DESC);

CREATE INDEX IF NOT EXISTS idx_records_source_status
    ON records (source_id, status, record_key ASC);

CREATE INDEX IF NOT EXISTS idx_change_events_source_created
    ON change_events (source_id, created_at DESC, event_id DESC);

CREATE INDEX IF NOT EXISTS idx_runs_source_started
    ON runs (source_id, started_at DESC, run_id DESC);
