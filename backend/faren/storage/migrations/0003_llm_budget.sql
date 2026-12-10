-- M2b LLM persistent token budget ledger and model failover configuration tables.
-- All timestamps use canonical 27-char fixed-width UTC (YYYY-MM-DDTHH:MM:SS.ffffffZ)
-- and UTC day keys use fixed-width YYYY-MM-DD so lexicographic ordering matches chronology.

CREATE TABLE IF NOT EXISTS llm_budget_ledger (
    reservation_id TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('source', 'global')),
    budget_key TEXT NOT NULL,
    reserved_tokens INTEGER NOT NULL CHECK (reserved_tokens >= 0),
    settled_tokens INTEGER NOT NULL DEFAULT 0 CHECK (settled_tokens >= 0),
    state TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'expired', 'released')),
    day_utc TEXT NOT NULL,
    created_at TEXT NOT NULL,
    settled_at TEXT,
    PRIMARY KEY (reservation_id, scope)
);

CREATE INDEX IF NOT EXISTS idx_llm_budget_ledger_day_scope_key_state
    ON llm_budget_ledger (day_utc, scope, budget_key, state);

-- Evolving enum columns (role, provider, response_format_mode) intentionally omit SQLite
-- CHECK constraints and are validated by Pydantic models on read/write (M2b b3).
CREATE TABLE IF NOT EXISTS model_configs (
    role TEXT NOT NULL,
    priority INTEGER NOT NULL CHECK (priority >= 0),
    target_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    base_url TEXT,
    extra_body_json TEXT NOT NULL DEFAULT '{}',
    supports_structured_output INTEGER NOT NULL DEFAULT 1 CHECK (
        supports_structured_output IN (0, 1)
    ),
    response_format_mode TEXT NOT NULL DEFAULT 'json_object',
    timeout_s REAL NOT NULL DEFAULT 30.0 CHECK (timeout_s > 0),
    max_tokens INTEGER NOT NULL DEFAULT 4096 CHECK (max_tokens >= 64),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (role, target_name)
);

CREATE INDEX IF NOT EXISTS idx_model_configs_role_priority
    ON model_configs (role, priority ASC, target_name ASC);
