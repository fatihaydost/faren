-- M6b Non-Blocking HITL Action Approval Queue & User-Defined Skills.
-- All timestamps use canonical 27-char fixed-width UTC (YYYY-MM-DDTHH:MM:SS.ffffffZ)
-- and ULID IDs are lexicographically time-sortable.
-- No existing tables are rebuilt; all additions are strictly additive.

-- Non-blocking HITL queue of Analyst-proposed MCP actions.
-- Parent references use ON DELETE SET NULL so executed/rejected/expired audit history survives
-- deletion of radars, sources, briefs, MCP servers, or pruned tool calls.
CREATE TABLE IF NOT EXISTS pending_actions (
    action_id TEXT PRIMARY KEY,
    radar_id TEXT DEFAULT NULL REFERENCES radars(radar_id) ON DELETE SET NULL,
    source_id TEXT DEFAULT NULL REFERENCES sources(source_id) ON DELETE SET NULL,
    brief_id TEXT DEFAULT NULL REFERENCES radar_briefs(brief_id) ON DELETE SET NULL,
    server_id TEXT DEFAULT NULL REFERENCES mcp_servers(server_id) ON DELETE SET NULL,
    server_name_snapshot TEXT NOT NULL CHECK (length(trim(server_name_snapshot)) > 0),
    tool_name TEXT NOT NULL CHECK (length(trim(tool_name)) > 0),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    rationale TEXT NOT NULL DEFAULT '',
    proposed_args_json TEXT NOT NULL DEFAULT '{}',
    executed_args_json TEXT DEFAULT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'executing', 'executed', 'failed', 'rejected', 'expired')
    ),
    tool_call_id TEXT DEFAULT NULL REFERENCES mcp_tool_calls(call_id) ON DELETE SET NULL,
    result_preview TEXT DEFAULT NULL,
    error_message TEXT DEFAULT NULL,
    decision_note TEXT DEFAULT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT DEFAULT NULL,
    executed_at TEXT DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_pending_actions_status_created
    ON pending_actions (status, created_at DESC, action_id DESC);

CREATE INDEX IF NOT EXISTS idx_pending_actions_created
    ON pending_actions (created_at DESC, action_id DESC);

CREATE INDEX IF NOT EXISTS idx_pending_actions_brief
    ON pending_actions (brief_id);

CREATE INDEX IF NOT EXISTS idx_pending_actions_pending_expires
    ON pending_actions (expires_at ASC)
    WHERE status = 'pending';

-- Portable user-defined (and future M7 built-in) Markdown+YAML Skills injected into Analyst.
CREATE TABLE IF NOT EXISTS skills (
    skill_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE CHECK (length(trim(slug)) > 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL CHECK (length(trim(instructions)) > 0),
    tags_json TEXT NOT NULL DEFAULT '[]',
    scope_radar_id TEXT DEFAULT NULL REFERENCES radars(radar_id) ON DELETE SET NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    is_builtin INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_skills_enabled_scope
    ON skills (enabled, scope_radar_id, name ASC);
