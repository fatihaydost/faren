-- M4a-2 self-healing core: repair_attempts (with single-running partial unique index),
-- health_canary_checks (daily cap & 24h DOM-fingerprint cache), and per-source incident counter.
-- Uses native SQLite CREATE TABLE + ALTER TABLE ADD COLUMN with foreign_keys = ON.

ALTER TABLE sources ADD COLUMN repair_attempts_for_incident INTEGER NOT NULL DEFAULT 0 CHECK (repair_attempts_for_incident >= 0);

CREATE TABLE IF NOT EXISTS repair_attempts (
    attempt_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    run_id TEXT DEFAULT NULL REFERENCES runs(run_id) ON DELETE SET NULL,
    from_spec_version INTEGER NOT NULL CHECK (from_spec_version >= 1),
    to_spec_version INTEGER DEFAULT NULL CHECK (to_spec_version IS NULL OR to_spec_version > from_spec_version),
    trigger_reason TEXT NOT NULL CHECK (trigger_reason IN ('extract_error', 'empty_drift', 'key_drift', 'manual')),
    attempt_number INTEGER NOT NULL CHECK (attempt_number BETWEEN 1 AND 2),
    status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'failed', 'rejected_shadow', 'exhausted')),
    patch_ops_json TEXT DEFAULT NULL,
    shadow_overlap_score REAL DEFAULT NULL CHECK (shadow_overlap_score IS NULL OR (shadow_overlap_score >= 0.0 AND shadow_overlap_score <= 1.0)),
    shadow_fill_rate REAL DEFAULT NULL CHECK (shadow_fill_rate IS NULL OR (shadow_fill_rate >= 0.0 AND shadow_fill_rate <= 1.0)),
    shadow_record_count INTEGER DEFAULT NULL CHECK (shadow_record_count IS NULL OR shadow_record_count >= 0),
    model TEXT DEFAULT NULL,
    detail TEXT DEFAULT NULL,
    llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    duration_ms REAL DEFAULT NULL CHECK (duration_ms IS NULL OR duration_ms >= 0.0),
    started_at TEXT NOT NULL,
    finished_at TEXT DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_repair_attempts_source_started
    ON repair_attempts (source_id, started_at DESC, attempt_id DESC);

CREATE UNIQUE INDEX IF NOT EXISTS ux_repair_attempts_single_running
    ON repair_attempts (source_id)
    WHERE status = 'running';

CREATE TABLE IF NOT EXISTS health_canary_checks (
    check_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    spec_version INTEGER NOT NULL CHECK (spec_version >= 1),
    dom_fingerprint TEXT NOT NULL CHECK (length(trim(dom_fingerprint)) > 0),
    outcome TEXT NOT NULL CHECK (outcome IN ('confirmed_drift', 'empty_ok', 'count_ok', 'inconclusive')),
    extracted_count INTEGER NOT NULL CHECK (extracted_count >= 0),
    estimated_count INTEGER DEFAULT NULL CHECK (estimated_count IS NULL OR estimated_count >= 0),
    llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0),
    total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    checked_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_health_canary_source_day
    ON health_canary_checks (source_id, checked_at DESC, check_id DESC);

CREATE INDEX IF NOT EXISTS idx_health_canary_cache_lookup
    ON health_canary_checks (source_id, spec_version, dom_fingerprint, checked_at DESC);
