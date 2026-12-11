-- M5 Agent X-Ray, Manual Hood, Fernet-Encrypted Secrets, Audit Log & App Settings.
-- All timestamps use canonical 27-char fixed-width UTC (YYYY-MM-DDTHH:MM:SS.ffffffZ)
-- and ULID IDs are lexicographically time-sortable.
-- No existing tables are rebuilt; all additions are additive.

-- Encrypted Tier 1 source credentials (and future M6/M7 token kinds).
-- Evolving `kind` column intentionally omits SQLite CHECK (validated by Pydantic per 0003 pattern).
-- Master Fernet key is NEVER stored in SQLite (external 0600 key file or FAREN_MASTER_KEY env).
CREATE TABLE IF NOT EXISTS secrets (
    secret_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    allowed_domains_json TEXT NOT NULL,
    ciphertext TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_secrets_name
    ON secrets (name ASC);

-- Persisted, strictly redacted X-Ray event timeline written atomically inside committing txns.
CREATE TABLE IF NOT EXISTS run_events (
    event_id TEXT PRIMARY KEY,
    source_id TEXT REFERENCES sources(source_id) ON DELETE CASCADE,
    radar_id TEXT REFERENCES radars(radar_id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(run_id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (source_id IS NOT NULL OR radar_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_run_events_source_event
    ON run_events (source_id, event_id DESC);

CREATE INDEX IF NOT EXISTS idx_run_events_radar_event
    ON run_events (radar_id, event_id DESC);

CREATE INDEX IF NOT EXISTS idx_run_events_run_event
    ON run_events (run_id, event_id ASC);

CREATE INDEX IF NOT EXISTS idx_run_events_created
    ON run_events (created_at ASC);

-- Redacted security/spec/model mutation audit ledger (NO ON DELETE CASCADE so delete audits survive).
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id TEXT PRIMARY KEY,
    actor TEXT NOT NULL CHECK (actor IN ('user', 'agent', 'system')),
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_log_created
    ON audit_log (created_at DESC, audit_id DESC);

CREATE INDEX IF NOT EXISTS idx_audit_log_resource
    ON audit_log (resource_type, resource_id, created_at DESC);

-- Lightweight key/value application preferences (e.g., ui_locale = 'tr' | 'en').
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
