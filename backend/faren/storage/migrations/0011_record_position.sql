-- Page order for records: the zero-based position of each record in the latest extraction.
-- Lists show records in the order the source page shows them instead of by record key.
-- Strictly additive: existing rows get the sentinel 2147483647 (sorted last, then by key)
-- until the next successful run writes their real position.

ALTER TABLE records ADD COLUMN position INTEGER NOT NULL DEFAULT 2147483647
    CHECK (position >= 0);

CREATE INDEX IF NOT EXISTS idx_records_source_status_position
    ON records (source_id, status, position, record_key);
