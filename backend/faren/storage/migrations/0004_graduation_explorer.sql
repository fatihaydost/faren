-- faren:foreign_keys_off
-- M2c graduation lifecycle, Explorer sessions, probation verifications, and sandbox_unavailable status.
-- Uses SQLite's 12-step table rebuild under runner-managed FK suspension so ON DELETE CASCADE child
-- rows are preserved atomically across `sources` and `runs` schema updates.

CREATE TABLE sources_new (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    seed_url TEXT NOT NULL CHECK (length(trim(seed_url)) > 0),
    active_spec_version INTEGER DEFAULT NULL CHECK (
        active_spec_version IS NULL OR active_spec_version >= 1
    ),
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
    schema_locked INTEGER NOT NULL DEFAULT 0 CHECK (schema_locked IN (0, 1)),
    probation_verified_runs INTEGER NOT NULL DEFAULT 0 CHECK (probation_verified_runs >= 0),
    probation_required_runs INTEGER NOT NULL DEFAULT 2 CHECK (probation_required_runs >= 1),
    last_healthy_bundle_id TEXT,
    last_run_at TEXT,
    last_healthy_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT INTO sources_new (
    source_id,
    name,
    seed_url,
    active_spec_version,
    graduation_state,
    health_state,
    baseline_established,
    consecutive_suspect_runs,
    schema_locked,
    probation_verified_runs,
    probation_required_runs,
    last_healthy_bundle_id,
    last_run_at,
    last_healthy_at,
    created_at,
    updated_at
)
SELECT
    sources.source_id,
    sources.name,
    (
        SELECT json_extract(ss.spec_json, '$.fetch_plan.seed_urls[0]')
        FROM source_specs ss
        WHERE ss.source_id = sources.source_id
          AND ss.version = sources.active_spec_version
    ),
    sources.active_spec_version,
    sources.graduation_state,
    sources.health_state,
    sources.baseline_established,
    sources.consecutive_suspect_runs,
    1,
    0,
    2,
    sources.last_healthy_bundle_id,
    sources.last_run_at,
    sources.last_healthy_at,
    sources.created_at,
    sources.updated_at
FROM sources;

DROP TABLE sources;
ALTER TABLE sources_new RENAME TO sources;

CREATE TABLE runs_new (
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
            'interrupted',
            'sandbox_unavailable'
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

INSERT INTO runs_new (
    run_id,
    source_id,
    spec_version,
    status,
    started_at,
    finished_at,
    duration_ms,
    records_extracted,
    changes_detected,
    llm_calls,
    total_tokens,
    health_metrics_json,
    error_message
)
SELECT
    run_id,
    source_id,
    spec_version,
    status,
    started_at,
    finished_at,
    duration_ms,
    records_extracted,
    changes_detected,
    llm_calls,
    total_tokens,
    health_metrics_json,
    error_message
FROM runs;

DROP TABLE runs;
ALTER TABLE runs_new RENAME TO runs;

CREATE INDEX IF NOT EXISTS idx_runs_source_started
    ON runs (source_id, started_at DESC, run_id DESC);

CREATE TABLE IF NOT EXISTS explore_sessions (
    session_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    state TEXT NOT NULL CHECK (
        state IN ('running', 'awaiting_approval', 'approved', 'rejected', 'failed')
    ),
    goal TEXT,
    feedback_note TEXT,
    seed_url TEXT NOT NULL CHECK (length(trim(seed_url)) > 0),
    confirm_schema_reset INTEGER NOT NULL DEFAULT 0 CHECK (confirm_schema_reset IN (0, 1)),
    snapshot_bundle_id TEXT REFERENCES snapshots(bundle_id) ON DELETE SET NULL,
    target_schema_json TEXT,
    target_record_key_json TEXT,
    candidate_spec_json TEXT,
    preview_records_json TEXT,
    preview_record_count INTEGER NOT NULL DEFAULT 0 CHECK (preview_record_count >= 0),
    turns_used INTEGER NOT NULL DEFAULT 0 CHECK (turns_used >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    duration_ms REAL CHECK (duration_ms IS NULL OR duration_ms >= 0),
    explorer_model TEXT,
    failure_reason TEXT,
    trace_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_explore_sessions_source_created
    ON explore_sessions (source_id, created_at DESC, session_id DESC);

CREATE INDEX IF NOT EXISTS idx_explore_sessions_state
    ON explore_sessions (state);

CREATE TABLE IF NOT EXISTS probation_verifications (
    verification_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    spec_version INTEGER NOT NULL CHECK (spec_version >= 1),
    run_id TEXT REFERENCES runs(run_id) ON DELETE CASCADE,
    bundle_id TEXT REFERENCES snapshots(bundle_id) ON DELETE SET NULL,
    record_set_fingerprint TEXT NOT NULL CHECK (length(trim(record_set_fingerprint)) > 0),
    outcome TEXT NOT NULL CHECK (
        outcome IN ('verified', 'unchanged_skipped', 'inconclusive', 'failed')
    ),
    overlap_score REAL CHECK (
        overlap_score IS NULL OR (overlap_score >= 0.0 AND overlap_score <= 1.0)
    ),
    grounded_canary_count INTEGER NOT NULL DEFAULT 0 CHECK (grounded_canary_count >= 0),
    canary_model TEXT,
    used_distinct_model INTEGER CHECK (
        used_distinct_model IS NULL OR used_distinct_model IN (0, 1)
    ),
    llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    diff_table_json TEXT,
    detail TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_probation_verifications_lookup
    ON probation_verifications (source_id, spec_version, record_set_fingerprint, outcome);

CREATE INDEX IF NOT EXISTS idx_probation_verifications_source_created
    ON probation_verifications (source_id, created_at DESC, verification_id DESC);
