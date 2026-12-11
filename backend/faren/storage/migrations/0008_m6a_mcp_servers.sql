-- M6a MCP Server Registry & Bounded Redacted Tool Call Audit Trail.
-- All timestamps use canonical 27-char fixed-width UTC (YYYY-MM-DDTHH:MM:SS.ffffffZ)
-- and ULID IDs are lexicographically time-sortable.
-- No existing tables are rebuilt; all additions are strictly additive.

-- Registered remote MCP servers (Streamable HTTP in M6a; transport column extensible without rebuild).
-- auth_secret_name carries DB-level ON DELETE RESTRICT backing SecretStore.delete() 409 integrity checks.
CREATE TABLE IF NOT EXISTS mcp_servers (
    server_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    transport TEXT NOT NULL CHECK (length(trim(transport)) > 0),
    endpoint_url TEXT NOT NULL,
    auth_secret_name TEXT DEFAULT NULL REFERENCES secrets(name) ON DELETE RESTRICT,
    auth_header_name TEXT NOT NULL DEFAULT 'Authorization',
    auth_prefix TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    timeout_s REAL NOT NULL DEFAULT 15.0 CHECK (timeout_s >= 1.0 AND timeout_s <= 60.0),
    discovered_tools_json TEXT NOT NULL DEFAULT '[]',
    tool_policies_json TEXT NOT NULL DEFAULT '{}',
    last_discovered_at TEXT DEFAULT NULL,
    last_error TEXT DEFAULT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mcp_servers_name
    ON mcp_servers (name ASC);

CREATE INDEX IF NOT EXISTS idx_mcp_servers_auth_secret
    ON mcp_servers (auth_secret_name);

-- Bounded, redact-before-truncate MCP tool execution history (90-day startup retention).
CREATE TABLE IF NOT EXISTS mcp_tool_calls (
    call_id TEXT PRIMARY KEY,
    server_id TEXT NOT NULL REFERENCES mcp_servers(server_id) ON DELETE CASCADE,
    tool_name TEXT NOT NULL,
    invocation_kind TEXT NOT NULL CHECK (invocation_kind IN ('test', 'read', 'approved_action')),
    args_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'timeout', 'blocked')),
    result_preview TEXT DEFAULT NULL,
    error_message TEXT DEFAULT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0 CHECK (duration_ms >= 0),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mcp_tool_calls_server_recent
    ON mcp_tool_calls (server_id, created_at DESC, call_id DESC);

CREATE INDEX IF NOT EXISTS idx_mcp_tool_calls_created_at
    ON mcp_tool_calls (created_at ASC);
