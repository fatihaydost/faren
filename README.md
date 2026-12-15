<p align="left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/brand/logo-light.svg" />
    <img alt="Faren" src="docs/brand/logo-light.svg" height="56" />
  </picture>
</p>

**Quiet watch over the web. Signal only when it moves.**

Faren is a local-first, self-healing web radar that turns web pages, PDF bulletins, and JavaScript-rendered SPAs into live structured tables and change-triggered briefings. Give Faren a URL and describe what you want to watch: an Explorer agent inspects the page (automatically choosing static HTTP, sandboxed PDF, or a hardened headless browser — and promoting clean SPA XHR endpoints down to direct HTTP), builds a typed Python extractor, you approve the preview to lock the schema, an independent verifier confirms the extractor matches the page, and from then on steady-state checks run locally inside a `--network=none` Docker sandbox at **$0 LLM cost**. When a real change happens, a change-triggered Analyst summarizes what moved across your Radar. When a site changes its HTML layout or migrates to a client-side SPA, a Health Canary confirms the drift and a bounded patch-based Repairer fixes the extractor or upgrades its acquisition tier without touching your locked schema or existing records.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/hero-live-table-en-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/hero-live-table-en-light.png" />
    <img alt="Faren source page: deep-green radar band with halftone scope, a status sentence and actions, compact schedule bar, change summary and TR/EN switcher in the sidebar" src="docs/screenshots/hero-live-table-en-light.png" width="100%" />
  </picture>
</p>

---

## How It Works

1. **Explore, Acquisition Tiers & Schema Lock:** Point Faren at a URL (static HTML, `.pdf` document, or JS-rendered SPA). A bounded Explorer agent (max 8 turns / 120k tokens / 180s) auto-detects the lightest working acquisition tier (`static_http`, sandboxed `pdf`, or `--network=none` `browser` — promoting clean verbatim `GET` XHR endpoints straight to `static_http`, with explicit warnings if a promoted endpoint uses a different host), writes a stateless Python extractor, tests it in an offline Docker sandbox, and shows you sample rows. Approving locks the record schema and record key so future runs stay consistent.
2. **Independent Verification (Probation):** Before graduating to $0 steady state, an independent verifier checks extractor outputs against the live snapshot across consecutive runs (preferring a distinct model). Mismatches return the source to inspection with a field-level diff table.
3. **$0 Scripted Steady State:** Graduated sources run deterministically inside a hardened `--network=none` Docker sandbox with SQLite diffing, silent baseline establishment, bulk-rotation summarization, and zero LLM calls on unchanged or routine runs.
4. **Radars, Change-Triggered Analyst & Self-Healing:** Group sources into scheduled **Radars**. The Analyst wakes only when real record changes occur, producing consolidated briefings and web alerts with host-verified links and one-click `👍 / 👎` feedback. If an extractor breaks, returns unexpected counts, or encounters a static→SPA migration, a grounded **Health Canary** distinguishes real site updates (`empty_ok` / `count_ok`) from layout/SPA drift (`confirmed_drift`), then a bounded **Repairer** generates a narrow patch (or upgrades `fetch_plan.tier` via `update_fetch_plan`), validates it via disk-only shadow replay on the failing snapshot, and graduates the repaired spec (`v2`) cleanly while preserving last healthy records.

---

## Product Views

> **Note:** The screenshots below were captured from the live local Faren app using seeded sample data. Both the web interface (navigation, tables, banners, dates, numbers, and error messages) **and** server-generated LLM Analyst summaries / host fallback alerts support native **Turkish (`TR`)** and **English (`EN`)** switching synced via `/api/preferences`.

### Multi-Source Radars & Consolidated Briefings
Group related sources under one Radar, run scheduled or manual checks, and read prioritized change summaries with verified record links.

![Academic Funding Radar band with its status sentence above linked sources and the consolidated summary](docs/screenshots/radar-briefs-en-light.png)

### Self-Healing Verification & Native Bilingual UI (`TR | EN`)
Switch between **Turkish (`TR`)** and **English (`EN`)** live under **Settings → Interface language**, via `?lang=tr|en`, or automatically from browser language. Below: a source automatically repaired to `v2` while awaiting post-repair verification (`Doğrulama 1/2`), keeping its last healthy records visible as stale until the first live check completes.

![Turkish interface showing post-repair self-healing verification v2 and TR/EN switcher](docs/screenshots/self-healing-tr-light.png)

### Multi-Tier Acquisition (Browser SPAs & Sandboxed PDFs)
Standard static pages stay uncluttered, while JS-rendered SPAs and PDF bulletins show a quiet acquisition mode indicator (`Browser` / `Tarayıcı` or `PDF`) alongside `Auto ($0)`. Untrusted PDFs are parsed exclusively inside the `--network=none` sandbox, and SPAs render in an isolated browser container behind Faren's host SSRF egress proxy.

![Browser-tier SPA source running at Auto ($0) alongside PDF and static sources](docs/screenshots/acquisition-tiers-en-light.png)

### Agent X-Ray, Version Diff & Manual Hood
Open the quiet **X-Ray** drawer on any source to inspect its persisted run timeline, 7-day token strip (`$0.00` steady-state vs. LLM-assisted runs), daily verification/repair meters, immutable `SourceSpec` version history, line-by-line unified diff (`v1 → v2`), offline sandbox dry-run editor, one-click rollback, and redacted snapshot previews (PDF bytes remain sandbox-only).

![Agent X-Ray drawer displaying immutable spec version history and unified extractor diff](docs/screenshots/xray-spec-diff-en-light.png)

### Encrypted Secrets & Live Model Failover Settings
Store domain-scoped Tier 1 HTTP authentication headers and cookies encrypted at rest with a local Fernet master key (`~/.config/faren/master.key`, mode `0600`) — values are write-only, never returned by the API, stripped on cross-origin/port-changing redirects, and scrubbed from logs and snapshots. Manage per-role model failover chains and monitor workspace-wide token usage under **Settings**, protected by the default `:free`-only guard.

![Settings view showing free-model guard, workspace token usage, and per-role failover chain](docs/screenshots/settings-secrets-models-en-light.png)

### MCP Server Registry, Default-Deny Tool Policies & Read-Only Test Runner
Register remote **Streamable HTTP** MCP servers under **Settings → MCP Servers** using encrypted domain-scoped `mcp_token` or `header` secrets. Discovered tools always default to **Disabled** regardless of server hints; only tools explicitly set to **Read-only** on an enabled server can be tested inline with redacted JSON arguments, bounded outputs, and recent call history.

![Settings MCP Servers tab showing default-deny tool policies and a live read-only test run](docs/screenshots/settings-mcp-en-light.png)

### Human-in-the-Loop Action Approval Queue & User-Defined Skills
When enabled MCP tools are configured with **Requires approval**, change summaries may propose follow-up actions into Faren's non-blocking **Actions** queue (`action.pending` SSE) without ever executing external writes autonomously. Inspect and edit JSON arguments before clicking **Approve & run** (backed by atomic CAS locking and live server/policy re-validation) or **Reject** to skip safely. Author portable Markdown+YAML **Skills** under **Settings → Skills** (workspace-wide or Radar-scoped, with one-click export/import) to guide change summaries while preserving `$0.00` unchanged checks.

![Non-blocking Action Approval Queue displaying a pending editable JSON proposal alongside a live executed MCP action](docs/screenshots/hitl-actions-en-light.png)

### Curated Starter Templates
Start tracking common real-world pages in seconds from **`+ Add source`** with Faren's built-in **Starter Templates** (*Scholarships & Grants*, *Price & Stock Watch*, *Competitor Catalog & Releases*, and *Municipal & Official Announcements*). Selecting a template prefills the goal and recommended acquisition tier (`static_http` or `browser`, automatically falling back when headless Chromium is unavailable) and lets you install its paired Markdown+YAML skill in one click.

![Add source modal displaying curated Starter Templates with one-click skill installation](docs/screenshots/starter-templates-en-light.png)

### Preference Learning Loop & Telegram Push Alerts
Vote `👍 / 👎` on change summaries in the web UI or straight from Telegram inline buttons. Under **Settings → Preferences**, distill repeated feedback into deterministic **`$0` `mute` / `boost` rules** (suppressing muted changes *before* calling the Analyst and feeding bounded recent feedback notes into change summaries) and manage optional **Telegram** push notifications with masked chat ID status, one-click test delivery, and inline callback sync.

![Settings Preferences tab displaying Telegram alert status alongside deterministic mute and boost rules](docs/screenshots/settings-preferences-telegram-en-light.png)

### Responsive Mobile Cards
Every view adapts cleanly to `360px` viewports with `>= 44px` touch targets, zero horizontal overflow, and the language choice one tap away in Settings.

<p align="center">
  <img alt="Faren mobile responsive view at 360px width" src="docs/screenshots/mobile-live-table-en.png" width="360" />
</p>

---

## Security & Cost Controls

- **Hardened `--network=none` Sandbox & Browser Isolation:** Generated Python extractors and PDF parsers (`pdfplumber` / `pypdfium2`) run as a non-root UID inside a read-only `--network=none` container with `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--pids-limit`, `--memory`, and `--cpus` caps — zero untrusted PDF code runs on the host. Tier 3 JS rendering runs in a separate `--network=none` `faren-browser` container with a strict custom seccomp profile, Chromium's sandbox enabled, reversed dual Unix sockets (host-bound control + egress sockets, bearer token never placed in container env/args), and a host SSRF egress proxy enforcing ports `80/443`, pinned DNS IPs, and per-fetch request/byte budgets (`docs/adr/001-docker-sandbox-transport.md`).
- **Default-Deny SSRF & Localhost Isolation:** Outbound fetches resolve DNS first, reject private/loopback/link-local/metadata IP ranges, and pin verified IPs with proper TLS SNI. The HTTP API binds strictly to loopback (`127.0.0.1` / `::1`) with Host and Origin validation.
- **Prompt-Injection Defenses & Telegram Link Safety:** Untrusted page text and user feedback notes are delimiter-isolated (`<<<UNTRUSTED_SNAPSHOT_DATA>>>`, `<<<UNTRUSTED_FEEDBACK_NOTES>>>`), linear-time URL stripping removes explicit URLs, bare domains, `tg://` / `tel:` / `file:` schemes, and fullwidth lookalikes from all LLM prose and Telegram free text, and clickable alert/brief links come exclusively from host-persisted `is_safe_clickable_http_url` record URLs (no userinfo, no backslashes, no control characters; Telegram messages send plain text without `parse_mode` and with `link_preview_options.is_disabled=true`).
- **Zero Surprise Spend:** Steady-state checks and deterministic `mute` / `boost` preference rules use `$0` LLM calls (all-muted change batches suppress the Analyst before any LLM call). By default, Faren enforces an OpenRouter `:free`-only allowlist and refuses paid models unless `FAREN_ALLOW_PAID_MODELS=1` is explicitly opted in, backed by a SQLite token budget ledger (`docs/adr/002-llm-router-patch-protocol.md`).
- **Write-Only Encrypted Source & MCP Secrets:** Domain-scoped Tier 1 HTTP headers/cookies (`header`/`cookie`) and remote MCP auth tokens (`mcp_token`/`header`) are encrypted with Fernet using a host-only `0600` key file (`~/.config/faren/master.key` or `FAREN_MASTER_KEY`), partitioned strictly by resource type with transactional `409` reference integrity across both sources and MCP servers, stripped on redirects across host/port/scheme boundaries, and dynamically redacted from logs, snapshots, X-Ray events, and MCP tool call records.
- **Safe Streamable HTTP MCP Client & Default-Deny Tool Policies:** Remote MCP servers run over a zero-dependency `httpx` JSON-RPC 2.0 Streamable HTTP client sharing Faren's pinned-IP SSRF transport (`follow_redirects=False`, remote HTTPS-only, single total timeout, `2 MiB` streaming cap, no arbitrary host `stdio` process spawning). Discovered tools default strictly to `disabled`, endpoint changes reset policies automatically, and only persisted `read_only` tools can be tested directly.
- **Non-Blocking HITL Action Queue & Zero-Dependency Markdown+YAML Skills:** The Analyst holds zero write tools; `require_approval` MCP proposals land in an atomic CAS `pending_actions` queue (7-day expiry, shared per-server lock, live server/tool/policy re-validation, redacted `<= 8 KiB` JSON arguments, full `mcp_tool_calls` + `audit_log` trail) and execute only after explicit human approval. User-defined Skills use a strict zero-dependency flat YAML frontmatter + Markdown parser/serializer (rejecting anchors, aliases, block scalars, duplicate keys, and control chars) injected as bounded guidance outside untrusted page blocks.
- **Pinned-IP Telegram Delivery & Inline Feedback Callbacks:** Optional Telegram notifications (`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` in `~/.config/faren/.env` or environment, never exposed by the API and scrubbed across `/bot<id>:<token>` paths) use Faren's pinned-IP TLS transport (`follow_redirects=False`, `<= 1 MiB` streaming cap, `10s` timeout), opaque `<= 64`-byte SQLite-backed callback tokens (`fb:u:<token>` / `fb:d:<token>`), and `asyncio.Lock`-serialized `getUpdates` polling that drops foreign chats without echoing and preserves existing web feedback notes.

---

## Quickstart

### Prerequisites
- Python **3.12+** and [`uv`](https://docs.astral.sh/uv/)
- Node.js **20+** and `npm`
- **Docker** (required for running generated Python extractors in the offline sandbox)
- Optional: an [OpenRouter](https://openrouter.ai/) API key for Explorer, Canary, Analyst, and Repairer LLM calls (`:free` models by default)

### 1. Install dependencies & build the sandbox image

```bash
uv sync
uv run faren sandbox build

# Optional (~1 GB Playwright/Chromium download; required only for JS-rendered SPA sources):
uv run faren browser build
```

### 2. Run the local demo (works offline, no API key required)

Starts the Faren API (`http://127.0.0.1:8000`) together with a local breakable fixture site (`http://127.0.0.1:8765`):

```bash
uv run faren demo
```

In a second terminal, start the web UI (`http://127.0.0.1:5173`):

```bash
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173` (append `?lang=en` or `?lang=tr`, or pick it under Settings → Interface language). For a step-by-step 10-minute walkthrough covering starter templates, probation, preference learning, HITL MCP, Telegram, self-healing, and X-Ray, see [`docs/DEMO.md`](docs/DEMO.md).

### 3. Enable LLM features & optional Telegram alerts

Provide an OpenRouter API key (and optionally `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`) via any of:
- Environment variable: `export OPENROUTER_API_KEY="sk-or-v1-..."`
- Default secrets file: `~/.config/faren/.env` (mode `600`, containing `OPENROUTER_API_KEY=...`)
- Custom file path: `export FAREN_SECRETS_PATH="/path/to/faren.env"`

Then launch the full server with the background scheduler enabled:

```bash
uv run faren
```

---

## Running Checks & Tests

```bash
# Backend lint, strict typing, and non-Docker tests
uv run ruff check backend
uv run ruff format --check backend
uv run mypy backend
uv run pytest -m "not docker and not llm_live"

# Real Docker sandbox & browser security + L4 tests (requires Docker + built sandbox and browser images)
uv run pytest -m docker

# Frontend strict typecheck, Vitest suite, and production build
cd frontend && npm run typecheck && npm test && npm run build
```

---

## Milestone Roadmap

| Milestone | Scope | Status | Verification |
|---|---|---|---|
| **M0 – M1b** | Core contracts, SQLite WAL, SSRF/TLS fetch, pure diff & quarantine, Offset light/dark UI, Live Table & Change Feed | Complete | CI + Browser audit |
| **M2a – M2c** | Hardened `--network=none` Docker sandbox, `LLMRouter` (`:free` guard & ledger), Explorer Agent, independent Canary probation → `$0` scripted | Complete | [M2-live.md](docs/evals/M2-live.md) |
| **M3** | Change-triggered Analyst Agent, multi-source Radars, background Scheduler, Web Alerts, `👍/👎` Feedback | Complete | [M3-live.md](docs/evals/M3-live.md) |
| **M4a** | Manual `rebaseline` (`0` LLM), 4-outcome grounded Health Canary, bounded patch-based Self-Healing Repairer | Complete | [M4a-live.md](docs/evals/M4a-live.md) |
| **UI & Public Prep** | Bilingual `TR \| EN` interface, XDG `~/.config/faren/.env` + `FAREN_SECRETS_PATH`, live screenshots | Complete | CI + Brave/Firefox audit |
| **M4b** | Acquisition tiers: sandboxed Playwright (`faren-browser`) + Host SSRF egress proxy, sandboxed `tier="pdf"`, `update_fetch_plan` | Complete | [M4b-live.md](docs/evals/M4b-live.md) |
| **M5** | Agent X-Ray, `SourceSpec` diff/manual dry-run/rollback, Fernet-encrypted Secrets, bilingual `TR \| EN` Analyst & templates, live `model_configs`, UI/a11y polish | Complete | CI + Brave/Firefox audit + L4 Docker |
| **M6a** | MCP Server Registry, zero-dependency pinned-IP Streamable HTTP client, default-deny tool discovery & `read_only` test runner, `Settings → MCP` bilingual UI | Complete | CI + Brave/Firefox audit + loopback E2E |
| **M6b** | Non-blocking HITL action approval queue (`PendingAction` + `action.pending` SSE), user-defined Markdown+YAML Skills CRUD/import/export & Analyst integration | Complete | CI + Brave/Firefox audit + loopback E2E |
| **M7** | Hardened Telegram URL/link safety, `$0` preference learning loop (`mute`/`boost` + feedback distillation), Telegram push & inline callbacks, starter template gallery, 10-minute demo script, L5 v1.0 eval | Complete | [M7-live.md](docs/evals/M7-live.md) |
| **M8** | Hybrid UI redesign: calm sidebar (Alerts/Actions inbox, Settings in the footer), interface language in Settings, deep-green radar band with halftone scope and a plain-sentence status line on source/radar pages, chip schedule bar, calmer briefs, pill filters, taste-skill anti-slop pass | In review | CI + Chrome/Firefox audit |

See [`STATUS.md`](STATUS.md) for detailed milestone status and test counts, [`docs/DEMO.md`](docs/DEMO.md) for the reproducible 10-minute live demo script, [`docs/spec/architecture.md`](docs/spec/architecture.md) for the full technical specification (`v2.2`), and [`docs/adr/`](docs/adr/) for architecture decision records.

---

## License

[MIT](LICENSE)
