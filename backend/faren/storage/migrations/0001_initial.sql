-- Minimal M0 baseline migration (domain tables enter in M1+ when first consumed).
CREATE TABLE IF NOT EXISTS app_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT OR IGNORE INTO app_metadata (key, value, updated_at)
VALUES ('schema_ready', '1', datetime('now'));
