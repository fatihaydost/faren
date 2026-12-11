<p align="left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/brand-identity/faren/kit/A/logo/full-color-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/brand/brand-identity/faren/kit/A/logo/full-color.svg" />
    <img alt="Faren" src="docs/brand/brand-identity/faren/kit/A/logo/full-color.svg" height="44" />
  </picture>
</p>

**Quiet watch over the web. Signal only when it moves.**

Faren is a local-first, self-healing web radar that turns web pages into live structured tables and change-triggered briefings. Give Faren a URL and describe what you want to watch: an Explorer agent builds a typed Python extractor, you approve the preview to lock the schema, an independent verifier confirms the extractor matches the page, and from then on steady-state checks run locally inside a `--network=none` Docker sandbox at **$0 LLM cost**. When a real change happens, a change-triggered Analyst summarizes what moved across your Radar. When a site changes its HTML layout, a Health Canary confirms the drift and a bounded patch-based Repairer fixes the extractor without touching your locked schema or existing records.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/hero-live-table-en-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/hero-live-table-en-light.png" />
    <img alt="Faren live records table with inline diffs, Auto ($0) badge, and TR/EN language switcher" src="docs/screenshots/hero-live-table-en-light.png" width="100%" />
  </picture>
</p>

---

## How It Works

1. **Explore & Schema Lock:** Point Faren at a URL. A bounded Explorer agent (max 8 turns / 120k tokens / 180s) inspects the cleaned primary DOM, writes a stateless Python extractor, tests it in an offline Docker sandbox, and shows you sample rows. Approving locks the record schema and record key so future runs stay consistent.
2. **Independent Verification (Probation):** Before graduating to $0 steady state, an independent verifier checks extractor outputs against the live snapshot across consecutive runs (preferring a distinct model). Mismatches return the source to inspection with a field-level diff table.
3. **$0 Scripted Steady State:** Graduated sources run deterministically inside a hardened `--network=none` Docker sandbox with SQLite diffing, silent baseline establishment, bulk-rotation summarization, and zero LLM calls on unchanged or routine runs.
4. **Radars, Change-Triggered Analyst & Self-Healing:** Group sources into scheduled **Radars**. The Analyst wakes only when real record changes occur, producing consolidated briefings and web alerts with host-verified links and one-click `👍 / 👎` feedback. If an extractor breaks or returns unexpected counts, a grounded **Health Canary** distinguishes real site updates (`empty_ok` / `count_ok`) from layout drift (`confirmed_drift`), then a bounded **Repairer** generates a narrow patch, validates it via shadow replay on the failing snapshot (checking key overlap against the last healthy snapshot when compatible), and graduates the repaired spec (`v2`) cleanly while preserving last healthy records.

---

## Product Views

> **Note:** The screenshots below were captured from the live local Faren app using seeded sample data. The entire web interface (navigation, tables, banners, dates, numbers, and error messages) supports **Turkish (`TR`)** and **English (`EN`)** live switching. Server-generated LLM Analyst summaries and host fallback alert templates currently emit Turkish prose (localized Analyst/template output is tracked for `M5`).

### Multi-Source Radars & Consolidated Briefings
Group related sources under one Radar, run scheduled or manual checks, and read prioritized change summaries with verified record links.

![Academic Funding Radar with linked sources and consolidated AI summary](docs/screenshots/radar-briefs-en-light.png)

### Self-Healing Verification & Native Bilingual UI (`TR | EN`)
Switch between **Turkish (`TR`)** and **English (`EN`)** live from the topbar (desktop) or header bar (mobile), via `?lang=tr|en`, or automatically from browser language. Below: a source automatically repaired to `v2` while awaiting post-repair verification (`Doğrulama 1/2`), keeping its last healthy records visible as stale until the first live check completes.

![Turkish interface showing post-repair self-healing verification v2 and TR/EN switcher](docs/screenshots/self-healing-tr-light.png)

### Responsive Mobile Cards
Every view adapts cleanly to `360px` viewports with `>= 44px` touch targets, zero horizontal overflow, and a one-tap language switch.

<p align="center">
  <img alt="Faren mobile responsive view at 360px width" src="docs/screenshots/mobile-live-table-en.png" width="360" />
</p>

---

## Security & Cost Controls

- **Hardened `--network=none` Sandbox:** Generated Python extractors run as a non-root UID inside a read-only container with `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--pids-limit`, `--memory`, and `--cpus` caps, exchanging snapshots and results strictly over mounted files (`docs/adr/001-docker-sandbox-transport.md`).
- **Default-Deny SSRF & Localhost Isolation:** Outbound fetches resolve DNS first, reject private/loopback/link-local/metadata IP ranges, and pin verified IPs with proper TLS SNI. The HTTP API binds strictly to loopback (`127.0.0.1` / `::1`) with Host and Origin validation.
- **Prompt-Injection Defenses:** Untrusted page text is sanitized, URL-like text is stripped from LLM-generated brief prose, and clickable alert/brief links come exclusively from host-persisted validated record URLs (never model-invented URLs).
- **Zero Surprise Spend:** Steady-state checks use `$0` LLM calls. By default, Faren enforces an OpenRouter `:free`-only allowlist and refuses paid models unless `FAREN_ALLOW_PAID_MODELS=1` is explicitly opted in, backed by a SQLite token budget ledger (`docs/adr/002-llm-router-patch-protocol.md`).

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

Open `http://127.0.0.1:5173` (append `?lang=en` or `?lang=tr`, or toggle `TR | EN` in the topbar).

### 3. Enable LLM features (Explore, Analyst, Self-Healing)

Provide an OpenRouter API key via any of:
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

# Real Docker sandbox security & L4 tests (requires Docker + built sandbox image)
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
| **M4b** | Acquisition tiers: sandboxed Playwright (`faren-browser`) + Host SSRF egress proxy, sandboxed `tier="pdf"`, `update_fetch_plan` | Planned | — |
| **M5** | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets store, UI/a11y polish | Planned | — |
| **M6** | MCP server integration, non-blocking HITL action approval queue, user-defined Skills | Planned | — |
| **M7** | Feedback-driven preference learning loop, Telegram notifications, template gallery, L5 evals | Planned | — |

See [`STATUS.md`](STATUS.md) for detailed open follow-ups and test counts, [`docs/spec/architecture.md`](docs/spec/architecture.md) for the full technical specification (`v1.7`), and [`docs/adr/`](docs/adr/) for architecture decision records.

---

## License

[MIT](LICENSE)
