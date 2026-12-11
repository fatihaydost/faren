# M6a Design Specification — MCP Server Registry, Safe Tool Discovery & Settings UI

- **Status:** Approved v2 (approved by `faren-arch` under owner delegation, owner veto open)
- **Visual System:** Set A (**Offset** — Stone `#F4F6F5` / `#FFFFFF`, Deep Pine `#1D4B43`, Crimson `#BE1A3C`, Terracotta Danger `#AF3925`; Night `#0B1110` / `var(--surface)` `#171D1C` via `prefers-color-scheme`, zero manual theme toggle, self-hosted `Atkinson Hyperlegible Next`, zero external URLs, **zero inline `style=` attributes anywhere in JSX**)
- **Languages:** Native bilingual **`TR | EN`** across every label, policy option, status chip, test runner, and localized error message.

---

## 1. Quiet Integration Principle

The main Live Table (`RecordsTable` + `ChangeFeed`) stays **100% calm and uncluttered**. MCP server management lives as a quiet 3rd tab inside **Settings (`Ayarlar` / `Settings`)**:

- **Tab 1:** `Gizli Anahtarlar` / `Secrets` (now supports 3-way `header` / `cookie` / `mcp_token` kind selector & label mapping, displays MCP server reference counts alongside source reference counts, and localizes `409` reference conflict errors cleanly for both sources and MCP servers). Tier 1 `SpecHistoryPanel` secret binding dropdown remains strictly filtered to `header` and `cookie` secrets (`mcp_token` never appears for Tier 1 sources).
- **Tab 2:** `Modeller` / `Models`.
- **Tab 3 (New in M6a):** `MCP Sunucuları` / `MCP Servers` (`role="tab"`, full 3-tab wrap-around `ArrowLeft`/`ArrowRight`/`Home`/`End` keyboard navigation across `secrets`, `models`, `mcp`, and `tabIndex={0}` on active `tabpanel`).

---

## 2. Settings → MCP Servers Layout

1. **Security & Default-Deny Notice Bar:**
   - Calm info banner: `"Yeni keşfedilen MCP araçları güvenlik gereği varsayılan olarak kapalıdır; yalnızca salt-okuma işaretlenen araçlar doğrudan test edilebilir."` / `"Newly discovered MCP tools default to disabled; only tools marked read-only can be tested directly."`
2. **Add MCP Server Form (`Yeni MCP sunucusu` / `Add MCP server`):**
   - `name` (required, 1–120 chars, unique), `endpoint_url` (`type="url"`, HTTPS required for remote; neutral scheme-free placeholder such as `mcp.example.com/mcp` with zero `http://`/`https://` literals in non-test TSX), optional `auth_secret_name` dropdown (filtered strictly to `header` / `mcp_token` secrets), `auth_header_name` (defaults to `Authorization`, visible when a secret is selected), `auth_prefix` (optional ASCII token `^[A-Za-z0-9._-]{0,32}$`; UI defaults to `Bearer` when an `mcp_token` secret is selected and `""` when a `header` secret is selected, cleared automatically when no secret is selected), `timeout_s` (`1`–`60`, default `15`), `enabled` checkbox.
   - Clear `>= 44px` submit button (`Sunucu ekle` / `Add server`).
3. **Registered MCP Servers List:**
   - Each server card shows: `name`, `Etkin` / `Devre dışı` (`Enabled` / `Disabled`) badge, `endpoint_url` (display text only), optional auth secret badge, `last_discovered_at` timestamp, calm localized `last_error` indicator if present, and `>= 44px` action buttons:
     - **`Araçları keşfet` / `Discover tools`** (`POST /api/mcp-servers/{id}/discover`) — permitted on both `enabled=True` and `enabled=False` servers for safe pre-enable inspection; connects via pinned-IP Streamable HTTP, updates `discovered_tools`, preserves existing policies only for tools still returned, prunes removed tools, and sets new tools to `"disabled"`.
     - **`Düzenle` / `Edit`** — inline edit form (`PUT /api/mcp-servers/{id}`); editing `endpoint_url` displays an inline note explaining that discovered tools and tool policies reset to empty/default-deny on endpoint change.
     - **`Sil` / `Delete`** — two-step inline confirmation (`DELETE /api/mcp-servers/{id}` sending `Content-Type: application/json` + `"{}"`).
4. **Discovered Tools & Per-Tool Policy Table (Inside Each Server Card):**
   - Lists discovered tools (`name`, plain-text `description`, optional hint chip `"Sunucu salt-okuma önerisi"` / `"Server read-only hint"` clearly distinguished from actual Faren policy).
   - Per-tool `<select>` policy (`44px` height, explicit `htmlFor`/`id`):
     - `disabled` → `Kapalı` / `Disabled` (default!)
     - `read_only` → `Salt-okuma` / `Read-only`
     - `require_approval` → `Onay gerektirir (M6b)` / `Requires approval (M6b)`
   - Save policies button (`Politikaları kaydet` / `Save policies`, `PUT /api/mcp-servers/{id}`).
   - **Inline Read-Only Tool Test Runner:** shown ONLY when the tool's saved policy is `"read_only"` and the server is `enabled`:
     - JSON arguments `<textarea spellCheck={false}>` styled with `var(--font-mono)` (never literal `monospace` in `app.css`), default `{}`, `>= 44px` **`Test et` / `Run test`** button (`POST /api/mcp-servers/{id}/tools/{tool_name}/test`), and bounded redact-before-truncate plain-text `<pre>` result (`var(--font-mono)`) + duration (`ms`) / status badge (`ok`, `error`, `timeout`, `blocked`).
5. **Recent MCP Tool Calls (`Son araç çağrıları` / `Recent tool calls`):**
   - Compact list under the server (`GET /api/mcp-servers/{id}/calls?limit=25`, `limit` bounded `1..100`) showing recent `mcp_tool_calls` rows (`tool_name`, `status`, `duration_ms`, timestamp, redacted error if failed).

---

## 3. Accessibility & Hygiene Contracts

- Zero inline `style=` attributes in JSX, zero hardcoded hex/rgb/rgba in `app.css`, **zero literal `monospace` keyword in `app.css`** (always `var(--font-mono)`), **zero `http://` or `https://` literals anywhere in non-test `frontend/src/**/*.{ts,tsx}`** (including `<input placeholder>`), zero `dangerouslySetInnerHTML` (matching `App.test.tsx` static hygiene gates).
- All buttons, inputs, selects, and tabs `>= 44px` tall; zero horizontal overflow at `360px` mobile and `1440px` desktop; WCAG AA contrast across Offset Light and Night (`var(--surface)`).
- Every dynamic input/select carries explicit `htmlFor`/`id` label association.
- Zero forbidden internal jargon or raw backend error leaks in `TR` or `EN`.
