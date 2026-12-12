# M6b Design Specification — Non-Blocking HITL Action Queue & User-Defined Skills

- **Status:** Approved v2 (approved by `faren-arch` M6b plan re-gate)
- **Visual System:** Set A (**Offset** — Stone `#F4F6F5` / `#FFFFFF`, Deep Pine `#1D4B43`, Crimson `#BE1A3C`, Terracotta Danger `#AF3925`; Night `#0B1110` / `var(--surface)` `#171D1C` via `prefers-color-scheme`, zero manual theme toggle, self-hosted `Atkinson Hyperlegible Next`, zero external URLs, **zero inline `style=` attributes anywhere in JSX**)
- **Languages:** Native bilingual **`TR | EN`** across every label, status chip, filter pill, form input, export preview, and localized error message.

---

## 1. Quiet Integration Principle

The main Live Table (`RecordsTable` + `ChangeFeed`) remains completely calm and uncluttered:

1. **Pending Actions Queue (`Eylemler` / `Actions`):**
   - Quiet `>= 44px` topbar button (`data-action="open-actions"`) next to the Alerts bell showing a numeric pending badge ONLY when `pendingActionCount > 0`.
   - On `360px` mobile (`.mbar`), `Eylemler / Actions` is exposed BOTH inside the mobile switcher menu (`.mbar-add-wrap`, alongside `Settings`, showing pending count) AND via a compact `>= 44px` icon+badge button (`padding: 0 6px`) inside the existing single `@media (max-width: 720px)` block with tight flex spacing (`gap: 6px`, `.mbar-switcher { min-width: 0; flex: 1 1 0; }`), verified at `360×800` with BOTH `unreadAlertCount > 0` AND `pendingActionCount > 0` for `scrollWidth <= clientWidth`.
   - Clicking opens **`ActionsPanel`** (`activeView === "actions"`).
   - Live `action.pending` SSE events update the badge count immediately (using authoritative `PendingActionsListResponse.pending_count`), refresh `ActionsPanel` when open, and announce calmly via the `sr-only` polite live region.
2. **User-Defined Skills (`Ayarlar → Yetenekler` / `Settings → Skills`):**
   - Quiet 4th tab inside **`SettingsView`** (`role="tab"`, full 4-tab wrap-around `ArrowLeft`/`ArrowRight`/`Home`/`End` keyboard navigation across `secrets`, `models`, `mcp`, `skills`, `tabIndex={0}` on active `tabpanel`, optional `radars?: readonly RadarSummaryDTO[]` prop passed from `App.tsx` defaulting to `[]` so standalone `SettingsView` tests make zero extra `/api/radars` requests).

---

## 2. ActionsPanel Layout (`Eylemler` / `Actions`)

1. **HITL Safety Notice Bar (`data-actions-hitl-banner="true"`):**
   - Calm banner: `"Önerilen dış eylemler asla otomatik çalışmaz; yalnızca siz parametreleri inceleyip onayladıktan sonra yürütülür."` / `"Proposed external actions never run automatically; they execute only after you inspect arguments and approve."`
2. **Status Filter Segmented Bar (Deterministic, User-Driven):**
   - `Onay bekleyen` / `Pending` (deterministic initial default when `ActionsPanel` mounts; NEVER auto-jumps when data refreshes or when the user switches tabs), `Tümü` / `All`, `Çalıştırılan` / `Executed`, `Reddedilen` / `Rejected` (`>= 44px` buttons). List responses carry authoritative `pending_count` so switching to `Executed`/`Rejected` keeps the topbar badge accurate.
3. **Action Cards (`data-action-id={action.action_id}`):**
   - **Header:** calm `title`, status chip (`Onay bekliyor` / `Pending approval`, `Çalıştırılıyor` / `Executing`, `Çalıştırıldı` / `Executed`, `Başarısız` / `Failed`, `Reddedildi` / `Rejected`, `Süresi doldu` / `Expired`), server + tool badge (`server_name_snapshot · tool_name` using `var(--font-mono)`), timestamps (`created_at`, and `expires_at` when pending).
   - **Rationale:** plain-text sanitized explanation from the summary pass (never raw HTML, zero URLs, zero forbidden internal jargon such as `"analyst"` or `"digest"`).
   - **When `status === "pending"`:**
     - Editable JSON arguments `<textarea className="mcp-args-textarea" spellCheck={false}>` (`var(--font-mono)`, explicit `htmlFor`/`id`, prefilled with pretty-printed `proposed_args_json`, client-side JSON object validation before calling backend).
     - Optional one-line decision note `<input>` (`htmlFor`/`id`, `<= 500` chars).
     - `>= 44px` primary button **`Onayla ve çalıştır` / `Approve & run`** (`data-approve-action={action.action_id}`) and `>= 44px` quiet button **`Reddet` / `Reject`** (`data-reject-action={action.action_id}`).
   - **When `status === "executed"` or `"failed"`:**
     - Displays both `proposed_args_json` (if edited) and redacted `executed_args_json` summary (`PendingActionDTO` explicitly exposes both fields), plus bounded `<pre className="mcp-result-pre">` showing `result_preview` and/or `error_message`, plus `executed_at` timestamp.
   - **When `status === "rejected"` or `"expired"`:**
     - Displays `decided_at` and optional `decision_note` calmly.

---

## 3. Settings → Skills Layout (`Yetenekler` / `Skills`)

1. **Trusted Guidance Notice Bar (`data-skills-info-banner="true"`):**
   - Explains that enabled Skills add concise user-authored guidance to change summaries (workspace-wide or scoped to a specific Radar) without running any LLM calls on unchanged checks.
2. **Create Skill Form (`data-skill-create-form="true"`):**
   - `name` (`1..120` chars), `slug` (`^[a-z0-9][a-z0-9_-]{0,63}$`, auto-suggested from `name` with Turkish ASCII transliteration `ç->c, ğ->g, ı/İ->i, ö->o, ş->s, ü->u`, stopping auto-overwrite once the user manually edits `slug`), `description` (`<= 500` chars), optional `scope_radar_id` dropdown (populated from `radars` prop, default `Tüm çalışma alanı` / `All workspace`), `tags` (comma-separated slugs `^[a-z0-9][a-z0-9_-]{0,31}$`, `<= 10`), `instructions` (`<textarea>`, Markdown guidance `1..4,000` chars), `enabled` checkbox, `>= 44px` submit button (`Yetenek ekle` / `Add skill`).
3. **Import Markdown Skill Form (`data-skill-import-form="true"`):**
   - Expandable section with `<textarea>` (`var(--font-mono)`, `spellCheck={false}`) accepting portable YAML frontmatter + Markdown (`<= 8 KiB`), optional `scope_radar_id` dropdown, and `>= 44px` **`Markdown içe aktar` / `Import Markdown`** button (`POST /api/skills/import`).
4. **Saved Skills List (`data-skills-list="true"`):**
   - Each card shows `name`, `slug` (`<code>`), `Etkin`/`Devre dışı` chip, scope chip (Radar name or global), tag chips, `description`, truncated instructions preview, and `>= 44px` actions:
     - **`Düzenle` / `Edit`** (inline edit form with `htmlFor`/`id`, `PUT /api/skills/{id}`).
     - **`Dışa aktar` / `Export`** (`GET /api/skills/{id}/export`, reveals portable Markdown+YAML `<pre>` with one-click copy).
     - **`Sil` / `Delete`** (two-step inline confirmation sending `DELETE` + `"{}"`).

---

## 4. Accessibility & Hygiene Contracts

- Zero inline `style=` attributes in JSX, zero hardcoded hex/rgb/rgba and **zero literal `monospace`** in `app.css` (strictly `var(--font-mono)`), **zero `http://` or `https://` literals** anywhere in non-test `frontend/src/**/*.{ts,tsx}`, zero `dangerouslySetInnerHTML`.
- All buttons, inputs, selects, textareas, and tabs `>= 44px` tall; zero horizontal overflow at `360px` mobile and `1440px` desktop; WCAG AA contrast across Offset Light and Night (`var(--surface)`).
- Explicit `htmlFor`/`id` on every input, select, and textarea; zero forbidden internal jargon (`FORBIDDEN_EN_JARGON_RE` — never `"analyst"` or `"digest"`) or raw English backend details in TR/EN.
