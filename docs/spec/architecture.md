# Faren — Architecture Specification (Approved v1.5)

- **Status:** Approved v1.5 (v1.4 + M2c C1–C11/D1–D6 plan-gate amendments — technical gate + product approval by Fable under owner delegation, owner veto open)
- **Date:** 2026-12-10
- **Repository:** `github.com/fatihaydost/faren` (private, MIT — independent implementation, zero code reuse from `stonith404/umpteenth`)
- **Local Workspace:** `<repo-root>`
- **Local Secrets:** `~/.config/faren/.env` (mode `0600`, never committed)
- **Git Authority:** Owner explicitly approved autonomous local commits, merges, PRs, and pushes to the private `fatihaydost/faren` repository for this project.

---

## 1. Intent, Course Context, Non-Goals & Anti-Goals

### 1.1 Product Identity
**Faren** (*"Quiet watch over the web. Signal only when it moves."*) is a horizontal, result-first **live web radar and self-healing autonomous agent platform** for everyday users, students/researchers, and SMBs (explicitly outside devtools and financial trading).

A user describes what they want to track across static websites, RSS/JSON feeds, dynamic JS pages, and PDFs (e.g., scholarships, price/stock drops, competitor catalogs, municipal announcements). Faren:
1. Explores each source autonomously and produces an immutable **`SourceSpec`** containing a declarative **`FetchPlan`** and a typed, stateless **`Extractor` (`SnapshotBundle -> Record[]`)** that runs inside a hardened `--network=none` Docker sandbox at `$0.00` LLM cost.
2. Tracks source health on an axis orthogonal to graduation—separating fetch errors from extraction drift, detecting silent failures and key drift with deterministic checks + a cheap LLM canary, and self-healing extractors automatically under a strict schema/key lock.
3. Wakes a prompt-injection-safe **Analyst Agent** *only* on confirmed non-empty diffs—synthesizing across multiple sources, scoring relevance from one-click (`👍/👎`) feedback, delivering Web/Telegram alerts with host-rendered links, and proposing non-blocking **human-in-the-loop (HITL) MCP actions**.

### 1.2 Course Context & Constraints (YAZ717)
- **Requirement:** Working autonomous AI Agent product (tool-calling, autonomous decision-making; chatbots, thin RAG wrappers, and static pipelines are rejected). No IEEE paper/statistical experiment required.
- **Schedule Strategy:** Flexible deadline if product quality is strong; therefore built as a strict **Core Spine (`M0`–`M3`)** that is independently demo-ready for full course credit, followed by **Expansion Layers (`M4`–`M7`)** built cleanly atop the same contracts.
- **Demo Format:**
  - *Core Demo (complete at M3):* Setup/Explore → preview approval & schema/key lock → deterministic `$0` scripted run → live change on our local breakable fixture site → change-triggered multi-source Analyst + `👍/👎` feedback.
  - *Full Demo (complete at M4–M7):* Adds live layout break (`v3`) → canary + self-healing repair → X-Ray rollback + non-blocking MCP HITL approval + Telegram alert.
- **Host Hardware:** x86_64 host CPU, 15 GiB RAM (~4 GiB free RAM), Docker 29. All concurrency budgets honor this ceiling.

### 1.3 Deployment Model, Scope Boundaries & Non-Goals
- **v1 Runtime Mode:** Single-user, `127.0.0.1` localhost web app, no login/auth gate in v1. API enforces strict `Host` (`127.0.0.1` / `localhost` / `[::1]`), `Origin` (localhost with explicit port allowlist derived dynamically from `{actual_bind_port, 5173}` so `--port` overrides do not break writes), and `Sec-Fetch-Site` (reject `cross-site`) validation with CORS disabled by default. **Every** state-mutating HTTP request (`POST`, `PUT`, `PATCH`, `DELETE`) — including bodyless triggers such as `POST /api/sources/{id}/run` (client sends `{}`) — **requires** an allowlisted `Origin` header (missing `Origin` is rejected even when `Sec-Fetch-Site: same-site`) AND `Content-Type: application/json` (forcing any cross-origin write into a CORS preflight that Faren refuses). `GET`/`HEAD` endpoints are strictly side-effect-free (enforced by tests/route audit). For physical mobile testing over USB, use `adb reverse tcp:5173 tcp:5173` and `adb reverse tcp:8000 tcp:8000` (`http://localhost:5173`) without loosening the localhost guard.
- **Authenticated Sources (v1):** Supported *only* on **Tier 1 HTTP** via secret HTTP headers or cookies injected by the host fetcher (secrets never enter sandboxes or `faren-browser`, as HTTPS `CONNECT` prevents host proxy header injection in Tier 3); interactive multi-step login flows are out of scope for v1.
- **Non-Goals:**
  - Kubernetes / Helm / multi-node actor clustering.
  - Mandatory Passkey / enterprise OIDC / multi-tenant RBAC.
  - Arbitrary user-authored Dockerfiles or mounting `docker.sock` into any container.
  - CAPTCHA / anti-bot bypassing (protected sites surface a clear warning to the user).
  - AGPL dependencies (strictly MIT / Apache-2.0 / BSD stack — e.g., `pdfplumber` [MIT] / `pypdfium2` [Apache-2.0], **never** `PyMuPDF`).
- **Anti-Goals:**
  - Behaving like a chatbot, thin RAG, or Python clone of Umpteenth (`Job/Bash/Log`).
  - Flooding users with false "all items are new" notifications on initial run or selector/key drift.
  - Exhausting free-tier API quotas through unguarded retry/repair loops.

---

## 2. System Architecture & Tech Stack

### 2.1 High-Level Data & Control Flow

```text
SourceSpec (active immutable version vN)
  ├── FetchPlan (seed URLs, pagination, max_pages, tier, actions[])
  │        │
  │        ▼  [Host Fetch Tier + Full SSRF Guard]
  │   SnapshotBundle (immutable multi-doc bundle stored in SQLite/disk)
  │        │
  │        ├──(Tier 2 PDF: raw PDF parsed inside --network=none sandbox via pdfplumber/pypdfium2)
  │        ▼
  └── Extractor Code (stateless Python: def extract(reader, log) -> list[dict])
           │  [Hardened Docker Sandbox: --network=none, RO rootfs, UID 10001]
           │  [Baked-in harness: read-only SnapshotReader + log() -> /out/output.json]
           ▼
    Records & Diff Engine (Host, deterministic)
      - First run = baseline (no alerts)
      - Per-field track_changes + first_seen/last_seen/gone semantics
      - Mass-churn / key-drift guard (deterministic first, then canary LLM)
           │
           ├──(Confirmed Drift)──► Repairer Agent (Host, max 2 attempts, Schema/Key Lock)
           │                         └─► Isolated Replay Shadow Test -> probation / needs_attention
           │
           ├──(No Confirmed Diff)─► Done ($0.00, 0 LLM calls)
           │
           └──(Confirmed Diff)───► Analyst Agent wakes (Host, ZERO write tools)
                                     - Multi-source synthesis + preference scoring (👍/👎)
                                     - Host-templated Web / Telegram alerts (record URLs only)
                                     - Structured ActionProposal[] -> Non-Blocking HITL Queue (M6)
```

### 2.2 Selected Tech Stack & Rationale
- **Backend:** Python 3.12+, `uv`, `ruff`, `mypy --strict` (with Pydantic plugin), FastAPI, Pydantic v2, SQLite (WAL mode + numbered SQL migrations), SSE real-time event stream, `httpx`, `beautifulsoup4` + `lxml`, `pdfplumber` (MIT) / `pypdfium2` (Apache-2.0), official `openai` async SDK for OpenAI-compatible / OpenRouter providers (zero LangChain; native Anthropic SDK deferred out of v1 per `ADR-002` R4), official `mcp` Python SDK (wired in M6).
- **Sandbox & Browser:**
  - `SandboxRunner` ABC/Protocol carrying a discriminated `ExtractorSpec = BuiltinExtractorRef | ExtractorCode` (`kind: "builtin" | "code"`) on `SandboxRequest.extractor`, fronted at runtime by a single `DispatchingSandboxRunner` that routes `"builtin" -> BuiltinExtractorRunner` and `"code" -> DockerSandboxRunner` (each runner accepts **only** its own `kind` and rejects the other with `SandboxConfigurationError`):
    - `BuiltinExtractorRunner` (M1): accepts only `BuiltinExtractorRef(kind="builtin", builtin_id=...)` resolved strictly from a closed, statically registered in-code registry (NEVER `importlib` or dynamic import from a DB string). LLM-authored code NEVER reaches `BuiltinExtractorRunner` or host `exec()` per `ADR-002` R6.
    - `DockerSandboxRunner` (default for untrusted/LLM extractors, M2a): accepts only `ExtractorCode(kind="code", source=...)` inside hardened containers behind the same `SandboxRunner` interface, verified against the shared 3-runner `SandboxRunner` contract test suite (`BuiltinExtractorRunner`, `LocalTestRunner`, `DockerSandboxRunner` producing identical outputs on identical extractor source). All **host** production code under `backend/faren/` (excluding `faren/testing/` and container-only assets under `faren/sandbox/image/`) contains zero `exec(`, `eval(`, `compile(`, or `importlib` calls, and host code NEVER imports `faren.sandbox.image` (enforced by AST test; `faren/sandbox/image/` is excluded from host runtime imports and packaged strictly as container build assets).
    - `LocalTestRunner` (`faren/testing/`): L1 unit-test double strictly for hand-authored test callables.
  - Dedicated `faren-browser` Chromium container (`Playwright`, wired in M4) behind a host SSRF egress proxy.
  - **Host-side agent loops:** Explorer, Repairer, and Analyst all execute in the host Python process—not inside the sandbox—using one thin structured-action loop over `LLMRouter.complete_structured` with role-specific prompts and typed Pydantic action envelopes (`ADR-002` R4).
- **Frontend:** React + TypeScript + Vite + Tailwind CSS + OpenAPI-generated TS types (`src/api/generated.ts`). Neutral `tokens.css` in M0; Set A (`Offset`) brand tokens (`#1D4B43` primary, `#F4F6F5` stone ground, `#E0304E` mark/"New" indicator only, `#BE1A3C` accessible UI accent, `#AF3925` danger) + self-hosted `Atkinson Hyperlegible Next` (OFL-1.1 `.woff2` in `frontend/public/fonts/`, zero external CDN requests) + narrow `design-taste-frontend` applied in M1b (live table/cards) and M5 (full X-Ray polish). Measured `ΔE2000(accent, danger)` exceeds `10` across light/dark scales (`#E0304E` vs `#D93E25` = `12.34`, `#E0304E` vs `#AF3925` = `14.15`, `#BE1A3C` vs `#AF3925` = `10.89`, dark `#F8606F` vs `#FE846E` = `11.32`). `#E0304E` (`4.47:1` on white, `4.11:1` on `#F4F6F5`) is **never** used as normal text colour (only mark, "New" indicator dot, icons, or large/bold display accents); status is never conveyed by colour alone (always icon + text label).

---

## 3. Core Architectural Contracts

### 3.1 Single Immutable `SourceSpec` Versioning (Resolves B3)
Instead of separate uncoordinated `playbooks` and `extractor_versions` tables, every source has an immutable, append-only version chain of **`SourceSpec` (`v1, v2, ...`)**. The `sources.active_spec_version` pointer selects the live version; **Rollback** simply updates this pointer atomically.

Each `SourceSpec` contains:
- `fetch_plan: FetchPlan` — declarative host-executed plan (`seed_urls`, `tier: static_http | feed | pdf | browser`, `pagination` rule, `max_pages` cap, optional `detail_link_selector`, optional bounded browser `actions[]`, optional `secret_header_refs`).
- `record_schema: RecordSchema` — typed field definitions (`name`, `type: str | int | float | bool | date | url`, `required: bool`, `track_changes: bool`, optional presentational `label: str | None = None` capped at `<= 40` single-line chars; **`label` is excluded from Schema Lock equality**, which checks `name`, `type`, `required`, `track_changes`, and `record_key`). `url` fields MUST be absolute `http://` or `https://` URLs (relative `/` paths rejected per `ADR-002` R3 because host notification templates render links directly from `record.url`).
- `record_key: list[str]` — non-empty ordered list of required field names in `record_schema` whose field types are restricted to `str | int | date | url` (**`float` and `bool` fields are forbidden in `record_key`** to prevent formatting/precision drift; no expression language per `ADR-002` R3). Duplicate normalized keys within a single run are rejected as a validation error.
- **Immutable & UTC-Normalized Contracts:** `SourceSpec` and `SandboxRequest` are immutable (`frozen=True`). All timestamps across Pydantic contracts (`SSEEvent.ts`, `HeartbeatPayload.server_time`, `Record`, `SnapshotBundle`, `ChangeEvent`, `RunResult`) use a single shared `UtcDatetime` type that rejects naive datetimes and normalizes to UTC; SQLite stores every timestamp in canonical fixed-width UTC format `YYYY-MM-DDTHH:MM:SS.ffffffZ` (always 6 fractional digits + `Z`) so lexicographic `TEXT` ordering equals chronological ordering.
- `expectations: Expectations` — `min_records: int`, `can_be_empty: bool`, `max_drop_ratio: float` (default `0.7`), `max_churn_ratio: float` (default `0.7`), `min_key_overlap: float` (default `0.6`), `min_fill_rate: float` (default `0.8`), plus approved sample records.
- `extractor: BuiltinExtractorRef | ExtractorCode` — discriminated union on `kind`:
  - `BuiltinExtractorRef(kind="builtin", builtin_id: str)`: references a closed, statically registered repository-resident Python extractor (never resolved via `importlib`/dynamic import from DB).
  - `ExtractorCode(kind="code", source: str)`: stateless Python source implementing `def extract(reader, log) -> list[dict]` (exact 2 positional parameters, verified by `validate_extractor_ast` per `ADR-002 Amendment 1`) executed strictly inside `DockerSandboxRunner` (M2a+).
- `learnings: list[Learning]` — concise technical notes captured by Explorer/Repairer (capped at `20` active learnings per `SourceSpec`).
- `author: Literal["explore", "repair", "manual", "rollback"]` & `summary: str` (`<= 500` chars).

**Patch-Based Updates (Locked in `ADR-002`):** Repairer defaults to `patch_extractor_blocks` (ordered exact unique `{search, replace}` blocks; unified diffs permanently prohibited), retaining `replace_extractor_code` as a controlled fallback for initial Explore `v1`, paradigm shifts, or Attempt 2 escalation, plus `add_learning`, `retire_learning`, and (M4) `update_fetch_plan` (requires user approval if domain changes). `patch_extractor_blocks` and `replace_extractor_code` reject `BuiltinExtractorRef` specs with `PatchError`. Every patch is validated with `ast.parse` + sandboxed dry-run (`DockerSandboxRunner`, never host `exec()`) before creating `vN+1`; partial patches are never applied.

### 3.2 `SnapshotBundle` & Pure Stateless Extractor Contract (Resolves B1, B2, B7)
- **Host produces `SnapshotBundle`:** Executing `FetchPlan` yields an immutable multi-document bundle (`bundle_id`, `source_id`, `fetched_at`, `documents: list[SnapshotDoc]` where each doc has `url`, `content_type`, `status_code`, `sha256`, `raw_bytes_path`, optional `captured_xhr: list[CapturedXHR]`).
- **Retention policy:** Keep snapshots for **30 days or the latest 50 snapshots per source (whichever retains more)**; snapshots referenced by any active/probation `SourceSpec` or Explore approval are pinned against pruning.
- **Strict sandbox boundary & unified Extractor ABI (`A1`, `R2`):** Because agent loops, fetching, state, diff, LLM calls, and MCP live on the host, both built-in extractors and untrusted `ExtractorCode` share one pure, stateless Python ABI:
  - Entrypoint: synchronous top-level `def extract(reader, log) -> list[dict[str, Any]]` (exact 2 positional arguments; enforced by `validate_extractor_ast` per `ADR-002 Amendment 1`).
  - **Minimal duck-typed `SnapshotReader` ABI:** `reader` is an immutable read-only object exposing:
    - `reader.bundle`: metadata with `.bundle_id: str`, `.source_id: str`, `.fetched_at: datetime | str`, and `.documents: tuple/list` where each document exposes `.url: str`, `.content_type: str`, `.status_code: int`, `.sha256: str`, `.raw_bytes_path: str`, and `.captured_xhr` (items exposing `.url`, `.method`, `.status_code`, `.content_type`, `.body_sha256`, `.raw_bytes_path`).
    - `reader.read_bytes(doc_or_rel_path) -> bytes` and `reader.read_text(doc_or_rel_path, encoding="utf-8") -> str` (confined strictly under `/in/files/`). Extractors never receive host paths or direct filesystem write access to `/in`.
    - Inside `DockerSandboxRunner`, the container harness implements this exact duck-typed surface using lightweight frozen dataclasses (requiring zero host `faren` package imports inside the image). The shared 3-runner contract suite verifies that identical extractor source yields identical records/logs/errors across `BuiltinExtractorRunner`, `LocalTestRunner`, and `DockerSandboxRunner`.
  - `log(level, message)`: records structured `debug | info | warn | error` log entries.
  - **Baked-in container harness & `/in/manifest.json` schema:** The container-only harness (`backend/faren/sandbox/image/harness.py`, copied to `/opt/faren/harness.py` at image build time—never bind-mounted, never imported by host code) reads `/in/manifest.json` (`{"schema_version": 1, "bundle_id": str, "source_id": str, "fetched_at": ISO-8601 UTC str, "documents": [{"url": str, "content_type": str, "status_code": int, "sha256": str, "raw_bytes_path": rel POSIX str, "captured_xhr": [...]}], "max_records": int}`), maps relative paths strictly under `/in/files/`, loads `/in/extractor.py`, invokes `extract(reader, log)`, and writes `/out/output.json` and `/out/logs.jsonl` itself. Untrusted extractor code never sees `emit()` or host paths; direct writes to `/out/output.json` remain bounded by kernel `RLIMIT_FSIZE` and hardened host validation.
  - **Permitted third-party imports inside sandbox image (for Explorer prompt & allowlist):** `beautifulsoup4` (`bs4`), `lxml`, `pdfplumber`, `pypdfium2`, `pydantic` (plus Python 3.12 stdlib).
  - No `fetch`, no `state.get/set`, no `llm`, and no `mcp.call` inside the sandbox. Scripted mode has **strictly `0` LLM calls** (semantic classification belongs exclusively to the change-triggered Analyst on the host).
- **Untrusted PDF safety:** Raw PDF bytes fetched by the host are converted to text/tables inside the `--network=none` sandbox using `pdfplumber` (MIT) / `pypdfium2` (Apache-2.0) so untrusted PDFs never parse inside the host process.

### 3.3 Hardened Docker Sandbox & Single-File Transport (Locked in `ADR-001`)
- Engine runs on the host; **`docker.sock` is never mounted into any container**.
- **Chosen Transport (`ADR-001`, Option A):** Read-only snapshot bind-mount (`/in:ro`) + two pre-created single-file bind-mounts (`/out/output.json:rw`, `/out/logs.jsonl:rw`) onto a `--read-only` `/out` directory (`0555`), bounded by kernel `RLIMIT_FSIZE` (`10 MiB`) + host pre-read `stat()` cap + hardened host Pydantic validation (max record cap, `RecursionError`/giant-int guard).
- Every sandbox container launches with the exact `ADR-001` flag set:
  - `--log-driver=none` (plus host bounded `64 KiB` stdout/stderr pipe read)
  - `--network=none`
  - `--cap-drop=ALL`
  - `--security-opt=no-new-privileges`
  - `--read-only` rootfs + `--tmpfs /tmp:rw,noexec,nosuid,size=64m`
  - Non-colliding non-root `--user 10001:10001` (`run_dir` `0700`, `/in` `0755`/`0644`, output files `0666`)
  - `--memory=512m --memory-swap=512m`, `--cpus=1`, `--pids-limit=64`, `--ulimit fsize=10485760:10485760`
  - Omit `--rm`; enforce host wall-clock timeout, inspect `State.OOMKilled` unconditionally (even on `exit_code == 0`), and `finally: docker rm -f`.
- **Locked-inputs sandbox image, allowlist license audit & Image ID pinning (`A2`, `R6`):**
  - `backend/faren/sandbox/image/Dockerfile` pins its base image by immutable registry digest (`FROM python:3.12-slim@sha256:...`) and installs Python dependencies with `pip install --require-hashes -r requirements.lock` (locked inputs; bit-for-bit identical build timestamps are not promised). `uv run faren sandbox build` builds the image tagged `faren-sandbox:<short-git-sha>` (and `faren-sandbox:latest` alias when configured) and runs an automated build-time **explicit license allowlist check**: every installed distribution reported by `importlib.metadata` must appear in the checked-in allowlist (`package -> approved MIT/BSD/Apache-2.0/PSF-2.0 license`), failing the build on any unlisted or unknown package rather than relying on unreliable denylist license fields.
  - `DockerSandboxRunner` inspects the local image's immutable **Image ID** (`docker image inspect --format '{{.Id}}'`, `sha256:...` — since locally built images have no `RepoDigests`), verifies it against optional `FAREN_SANDBOX_IMAGE_DIGEST` (exact Image ID match) when configured, and launches `docker run` using that **verified Image ID** (never a mutable tag, eliminating verify-to-run tag swaps). It **never** auto-pulls or auto-builds images at runtime and surfaces an actionable error (`uv run faren sandbox build`) on missing/mismatched images.
  - **Mandatory CI L3 gate:** GitHub Actions runs a dedicated `l3-docker` job on `ubuntu-latest` (real Docker + cgroup v2, cached image build) executing `uv run pytest -m docker -v -rs` with **`0 skipped`** (including the `704 MiB` `--memory-swap=512m` regression test; any CI runner swap/cgroup anomaly must be empirically measured and documented in `ADR-001`, never skipped).
- **Global Host Concurrency Semaphore, Instance-Scoped Orphan Reaper & Docker-Unavailable Degradation (`A7`, `n1`, `n2`):**
  - App lifespan instantiates a single shared `asyncio.Semaphore(2)` for `DockerSandboxRunner` (and max **1 active browser fetch** in M4). Every sandbox container carries both `--label faren.sandbox=1` and an instance-scoped label `--label faren.sandbox.instance=<sha256(resolved_run_base_dir)[:12]>` so startup orphan reaping (`docker ps -aq --filter label=faren.sandbox=1 --filter label=faren.sandbox.instance=<id>` → `docker rm -f`) and stale `run_dir` cleanup never kill concurrent L3 test runs or a second Faren instance on the same host; shutdown forcibly removes all containers active in this runner instance.
  - **Runtime dispatch & graceful degradation without Docker:** `DispatchingSandboxRunner` routes `"builtin"` to `BuiltinExtractorRunner` and `"code"` to `DockerSandboxRunner`. If the Docker daemon is unreachable/stopped, Faren still starts cleanly and runs `builtin` sources normally; `code` sources return `SandboxStatus = "sandbox_unavailable"`. The orchestrator handles `sandbox_unavailable` like a transient infrastructure/fetch error: `health_state` and `consecutive_suspect_runs` stay unchanged (never classified as extraction drift), and M2c introduces the dedicated `RunStatus = "sandbox_unavailable"` (via 12-step `runs` rebuild in `0004_graduation_explorer.sql`) with persistent infrastructure-error surfacing in the UI.

### 3.4 Fetch Tiers, Dedicated `browser` Container & SSRF Guard
- **Tier 1 (`static_http` / `feed`):** Host `httpx` with full SSRF transport (resolved IP pinning with SNI/Host preservation—validated early in M1).
- **Tier 2 (`pdf`):** Host fetches raw PDF bytes with SSRF guard + size cap → parsed inside `--network=none` sandbox.
- **Tier 3 (`browser` — wired in M4):** Separate `faren-browser` container (~1 GB RAM limit, single Chromium, concurrency = 1, fresh `BrowserContext`, images/fonts/media aborted, auto-restart every N pages). Declarative `fetch_rendered(url, actions[])` (`wait_for`, `click`, `scroll`, `fill`) returns rendered HTML + captured XHR/JSON so Explorer can promote JSON-backed sites down to Tier 1 HTTP.
- **Full SSRF Guard (both HTTP and `browser`):**
  - Only `http://` and `https://`.
  - Resolve DNS first; block loopback, RFC1918 private, link-local, cloud metadata (`169.254.169.254`), CGNAT (`100.64.0.0/10`), host gateway, and IPv6 ULA/link-local.
  - Pin resolved IP (defeats DNS rebinding); follow redirects manually and re-validate every hop.
  - **Explicit Local-Fixture Exception (`FetchPolicy.dev_loopback_allow: frozenset[tuple[str, int]]`):** To allow L4 local breakable fixture testing without disabling SSRF or adding hidden test backdoors, `dev_loopback_allow` is populated **exclusively** at process startup from config/env (`FAREN_DEV_LOOPBACK_ORIGINS`, comma-separated exact literal loopback `ip:port` pairs such as `127.0.0.1:8765` or `[::1]:8765`, default empty) and is immutable at runtime (never modifiable via API or UI). Hostnames (e.g., `localhost`) are rejected; entries matching Faren's own API bind port are rejected at startup so Faren cannot SSRF itself. Matching requires exact `(ip, port)` equality (no wildcard ports) and is re-validated on every redirect hop (a fixture redirecting to another port or `169.254.169.254` is rejected). When non-empty, active allowed origins are logged at startup and reported in `GET /api/health`.
  - For `browser`, route *all* Chromium egress (including `fetch`, `img`, `iframe`, WebSockets, service workers) through a host-side SSRF-validating egress proxy—not just Playwright route interception.
- **Secrets never enter sandboxes:** Bound secrets (headers/cookies) are injected only by the host fetcher on exact allowed domains.

### 3.5 Deterministic Diff Contract (Resolves B4)
The `records/` engine owns all diff semantics:
1. **Baseline Run:** The first successful run of a source establishes the baseline state (`first_seen = now`, `last_seen = now`, `status = active`) and emits **zero user notifications**.
2. **Per-Field `track_changes`:** Only fields with `track_changes = true` trigger `Changed` events; volatile fields (e.g., `"3 hours ago"`, view counts) have `track_changes = false` and update silently.
3. **Sliding-Window `gone` Semantics:** Missing records are marked `status = gone` (preserving `first_seen` / `last_seen`) rather than hard-deleted, and **`gone` events do not alert by default** unless the user opts in (prevents daily noise on "latest 20 posts" pages).
4. **Canonical Key Normalization:** `record_key` field values are normalized with **Unicode NFC + trim + internal whitespace collapse (case-preserving — never `lower()`)** before matching so case-sensitive IDs and URL slugs do not collide.
5. **Deterministic Mass-Churn Guard (built in M1, before any LLM):** If `> max_churn_ratio` (default `70%`) of active records simultaneously appear as new+gone on a source with `>= 5` prior records, the diff is **quarantined** (alerts held) immediately.

### 3.6 Two Orthogonal State Machines: Graduation & Health (Resolves B5, B6)

**Axis 1 — Graduation (`source.graduation_state`) & Explore Session State (`explore_sessions.state`):**
```text
Source graduation_state:
  exploring ──(user approves preview + Schema Lock)──► probation (k/2) ──(2 distinct-record-set verified runs)──► scripted
      ▲                                                       │                                                      │
      ├────────────────(verification / canary failure)────────┘                                                      │
      └────────────────────────────────────(manual pin_to_agent / re-explore)────────────────────────────────────────┘

Explore session state (explore_sessions.state while source.graduation_state == "exploring"):
  running ──(Explorer finish)──► awaiting_approval ──(approve)──► approved (source -> probation 0/2)
      │                                 │
      └──(give_up / cap / error)──► failed
                                        └──(reject / feedback)──► rejected (cancel or new session)
```
*(Design note `R1`: Keeping `awaiting_approval` and `failed` on `explore_sessions.state` rather than adding values to `sources.graduation_state` keeps the `sources.graduation_state` enum clean. Whenever a migration must alter a `CHECK`-constrained table—such as `0004_graduation_explorer.sql` rebuilding `sources` to add `seed_url`, nullable `active_spec_version`, `schema_locked`, and `probation_*`, and rebuilding `runs` to add `'sandbox_unavailable'`—it MUST follow SQLite's 12-step table rebuild with `PRAGMA foreign_keys=OFF` toggled **outside** the transaction, read-back verification (`PRAGMA foreign_keys == 0`), `PRAGMA foreign_key_check`, unconditional `rollback()` before restoring `PRAGMA foreign_keys=ON` in `finally`, and L1 populated-database + fault-injection/BaseException tests proving zero child-row loss. While `source.graduation_state == "exploring"`, `/run` and `/replay` return `409 Conflict`; unapproved brand-new exploring sources with `active_spec_version IS NULL` may be deleted via `DELETE /api/sources/{id}` including snapshot files on disk.)*
- **Bounded Explorer Action Loop (`A4`, `R3`, `n3`, `n4`):**
  - Explorer runs in the host process over `LLMRouter.complete_structured` using a closed discriminated action union:
    - `inspect(selector: str | None, text_range: tuple[int, int] | None)`: host-side read-only bounded slice of the cleaned snapshot DOM/text, enforcing selector length cap (`<= 256` chars), parse timeout, and excerpt output cap (`<= 4,000` chars).
    - `propose_spec(record_schema, record_key, expectations, extractor_code, summary)`: proposes candidate `SourceSpec v1` (`FetchPlan` fixed to single-page `static_http` on the user-provided seed URL in M2; no pagination). **Automatic host dry-run in the same turn (`R3`):** immediately upon `propose_spec`, the host clamps/derives safe `Expectations` defaults (`can_be_empty=False` unless explicitly confirmed, `max_churn_ratio <= 0.7`, `min_records` derived/bounded from dry-run sample), runs `validate_extractor_ast`, checks the AST literal-memorization gate, executes `DockerSandboxRunner`, and returns bounded sample records + diagnostics in the same turn result (saving an LLM round-trip per iteration).
    - `finish(reason)`: valid **only** when the latest `propose_spec` automatic dry-run succeeded; transitions `explore_sessions.state -> "awaiting_approval"`.
    - `give_up(reason)`: aborts exploration cleanly without persisting any partial `SourceSpec`.
  - **No `fetch` action:** The user supplies the seed URL and the host fetches it once under full SSRF protection; Explorer can never choose or fetch new URLs.
  - **Hard session caps & concurrency (`R3`, `C9`):** Max **8 turns**, **`120,000` total tokens** (accounting for `prompt_tokens + completion_tokens + reasoning_tokens` across all router attempts, including failed/truncated retries, so stateless chat history re-sends fit comfortably across iterative fixes), and **`180s` (3 minutes) wall-clock deadline**; hitting any cap forces `give_up` with zero partial spec saved. At most **1 globally active running explore session** is permitted across all sources (`409 Conflict` on a second concurrent start), and exploration shares the per-source lock with monitoring runs so explore and run never overlap on the same source.
  - **Context hygiene & prompt-injection defense:** Host strips `<script>`, `<style>`, and `<svg>`, selects the primary content subtree, and caps initial DOM skeleton + excerpts at **`12,000` chars** (`~3–4k` tokens) so multi-turn chat history fits cleanly inside the `120k` token budget; deeper slices are pulled via `inspect`. Untrusted snapshot content is wrapped inside an explicit untrusted-data delimiter block; Explorer holds zero write tools, its sole output is a preview awaiting user approval, and Explorer-authored code runs strictly inside `DockerSandboxRunner`.
  - **Preview approval & Schema Lock:** In `awaiting_approval`, the user reviews sample records, `RecordSchema`, `record_key`, and host-clamped `Expectations`. Approving permanently locks `RecordSchema` and `record_key` (Schema Lock enforced at API and repository layers) and transitions `source.graduation_state -> "probation"` (`0/2`). Rejecting allows cancelling or launching a new exploration session with one optional free-text feedback note from the user.
- **Anti-Memorization, Independent Canary & Probation (`A5`, `A6`, `R4`, `R5`, `n6`):**
  - **Distinct record-set probation (`N = 2`, `R5`):** A probation run advances the counter (`k -> k+1`) **only** when the extracted record set genuinely differs from previously verified probation runs **under the same `spec_version`** (scoped by `(source_id, spec_version, record_set_fingerprint)` where fingerprint hashes sorted normalized `(record_key, tracked_fields)`—NOT raw HTML SHA-256, which fluctuates on CSRF tokens/timestamps). The local breakable fixture adds a `v1b` mode with identical DOM structure and distinct announcement items. During `probation`, the source monitors normally: when a run produces an already-verified record set for the active `spec_version`, **zero canary LLM calls are invoked (`0` LLM)** and the counter remains unchanged. Because the background scheduler arrives in M3, M2 advances probation explicitly via user-triggered "Run now" or **verification-only deterministic replay** (`POST /api/sources/{id}/replay`) over stored snapshots owned by that source (replay runs extraction + fingerprint + canary and updates only `probation_verifications`/graduation counters, never mutating `records`, `change_events`, `health_state`, or `last_run_at`; if only 1 distinct record set exists, the source remains cleanly at `probation 1/2`).
  - **AST literal-memorization gate (M2, `n6`):** Reject any candidate `ExtractorCode` whose folded AST string/`bytes`/f-string literals contain (via **substring containment** after NFC/whitespace normalization) `> 20%` of the distinct **non-trivial** extracted field values (normalized string values with length `>= 8` chars; when `< 5` distinct non-trivial values exist, reject iff `>= 2` values are memorized, avoiding false rejects on tiny sets; extended by M4's full literal-ratio heuristic).
  - **Minimal independent canary verification (`R4`):**
    - Executes in probation runs **after** extraction + validation + fingerprinting and **before** Stage 5 DB commit (outside any `db.run` transaction, under the source lock, with an explicit `call_deadline_s`).
    - Receives the **same cleaned primary content subtree** (preserving key semantic attributes `href`, `data-*`, `datetime`, `id`, `class`) in a fresh context that **never receives Explorer's code or output**, extracting up to `K = 5` sample records.
    - Prefers a **distinct model target** on the `canary` role chain via `LLMRouter.complete_structured(..., exclude_target_names=...)` (falling back to a distinct prompt and isolated context only if no second free model is configured).
    - **Grounding filter:** Grounding checks raw extracted strings against normalized cleaned DOM text, extracted `href` URLs, and semantic attributes (type normalization occurs only at the comparison step). Ungrounded canary records are discarded. If `< 3` grounded canary records remain when the extractor produced `>= 3` records, classify as **inconclusive** and perform **1 retry** on the next canary chain target (via `exclude_target_names`) rather than immediately failing the source. Infrastructure errors (`BudgetExceededError`, `LLMChainExhaustedError`, unconfigured LLM, validator timeout) also resolve as **inconclusive** without demoting the source or skipping the normal diff.
    - **Matching & failure behavior (`R4`, `R5`):** Compare grounded canary records against extractor output with **denominator = `len(grounded_canary)`** via normalized `record_key` overlap `>= 0.6` + tolerant tracked-field match (or non-key tracked-field fingerprint matching when `record_key` is synthetic/ungroundable in canary output). Passing `2/2` distinct verified runs promotes to **`scripted`** (`$0.00`, 0 LLM calls, proven via `ForbiddenLLM`). On a first `failed` result, if a distinct second canary target exists on the chain, perform 1 confirmation attempt (if targets disagree, classify `inconclusive`). On confirmed canary failure, **do NOT apply that run's diff** (emit `0` non-quarantined `ChangeEvent`s, close the run as `quarantined` with `canary_mismatch: ...`), and return the source to `exploring` with a user-visible diff table while **keeping Schema Lock, `active_spec_version`, and existing records intact by default** (changing `RecordSchema`/`record_key` requires an explicit user baseline-reset confirmation). UI shows localized progress (e.g., `Doğrulama 1/2` in Turkish UI; internal state `probation`).

**Axis 2 — Health (`source.health_state`):**
```text
healthy ──(anomaly/quarantine)──► suspect ──(confirmed)──► confirmed_drift ──► repairing (max 2) ──► probation ──► healthy
  ▲                                  │                                               │
  └──(bulk change / empty_ok)────────┘                                               └──(budget exhausted)──► needs_attention
(hard extraction error while fetch succeeded goes directly: healthy ──► confirmed_drift)
```
- **Fetch vs. Extraction Error Separation:** HTTP `403`, `429`, CAPTCHA/bot challenge, DNS/timeout errors **never trigger Repair**; they record `fetch_error`, back off exponentially, or surface a user warning.
- **Health Metrics per Run:** record count vs rolling median (cold start uses `min_records`), key overlap with previous run (adjusted for sliding-window sources), required-field fill rate, DOM skeleton fingerprint.
- **Decision Order & Quarantine Exit Paths:**
  1. **Hard extraction / schema validation error (`exit != 0`, `extractor_error`, `validation_error`, `timeout`, or broken DOM layout such as `v3-layout`) while fetch succeeded:** Never classified as `fetch_error`; do NOT apply diff and keep prior active records visible with a stale badge.
     - **In M1 (pre-M4 Repairer):** Transition `health_state -> "suspect"` (incrementing consecutive-suspect count; escalating to `"needs_attention"` with a single incident event after `N = 3` consecutive suspect runs).
     - **In M4+:** Transition `confirmed_drift -> repairing`.
  2. **Mass-churn quarantine (`> max_churn_ratio`, default `0.7`, on sources with `>= 5` prior active records):** Run **deterministic check first (no LLM)**: select fingerprint fields as non-key fields with `track_changes = true` and `type != "url"` (falling back to all non-key `type != "url"` fields if none are tracked; if no such fields exist, classify as genuine bulk rotation). Compute multiset match ratio between gone and new records against `KEY_DRIFT_MATCH_THRESHOLD = 0.5`:
     - If match ratio `>= 0.5` (non-key fields match prior records while keys changed) → **key drift confirmed** (`needs_attention` with `<= 1` `ChangeEvent(kind="incident", quarantined=True)` in M1; `confirmed_drift -> repairing` under Schema/Key Lock in M4+).
     - If match ratio `< 0.5` (non-key fields genuinely do not match, e.g., whole seasonal catalog rotated) → release as a **single summarized bulk-change event** (`ChangeEvent(kind="bulk_summary", quarantined=False)`) → `suspect -> healthy`.
  3. **Low/zero-record anomaly (`record_count == 0` when `can_be_empty=False`, or below `min_records` / `max_drop_ratio` threshold while fetch succeeded):** Hold alerts and **do NOT apply the diff** (do not mark prior active records `gone`; keep last healthy records visible with a stale badge derived from `health_state != "healthy"`).
     - **Initial run with no baseline:** If `record_count == 0` and `can_be_empty=False`, do NOT establish a baseline — keep source awaiting baseline and transition `health_state -> "suspect"` (subject to the same `N = 3` escalation). If `can_be_empty=True`, establish an empty baseline cleanly (`healthy`, zero alerts).
     - **In M1 (pre-M4 LLM canary):** Transition `health_state -> "suspect"` (incrementing consecutive-suspect count; escalating to `"needs_attention"` with a single `ChangeEvent(kind="incident", quarantined=True)` after `N = 3` consecutive suspect runs). The next healthy run resets the consecutive-suspect counter and automatically recovers from `suspect` or `needs_attention` back to `"healthy"`.
     - **In M4+:** Run **1 cheap LLM canary** (*"Roughly how many items matching `<schema summary>` appear in this snapshot?"*). Canary sees items while extractor saw none → `confirmed_drift` → `repairing`; canary also sees none → `empty_ok` → `suspect -> healthy`.
- **Repair Acceptance & Budget:** Candidate patch must pass `ast.parse` + isolated **Replay Shadow Run** inside `DockerSandboxRunner` against the broken snapshot (and last healthy snapshot when compatible), producing valid schema, healthy fill rate (`>= 0.8`), **`min_key_overlap` (`>= 0.6`) against the last healthy record set for key-drift/layout repairs**, and intact `RecordSchema`/`record_key`. Hardcoded-literal cheating patches are caught by a second distinct snapshot check during `probation` plus an AST literal-ratio heuristic (`ADR-002`). Max **2 repair attempts per incident**; if exhausted → `needs_attention`, while last healthy records stay visible with a stale timestamp badge.
- *(Note on content hash:* Raw HTML often changes on CSRF tokens/timestamps; content-hash skip is an optional micro-optimization only—the `$0.00` guarantee comes from `scripted` deterministic extraction.)

### 3.7 Analyst Agent, Notification Safety, Preferences & MCP HITL
- **Change-Triggered Only:** Zero confirmed `ChangeEvent`s → Analyst does not run (`$0.00`).
- **Prompt Injection Defense:** Analyst receives untrusted page content, therefore holds **zero write tools**. It outputs only validated Pydantic objects: `RadarBrief`, `ItemScore[]`, and (M6) `ActionProposal[]`.
- **Safe Notification Rendering:** Telegram and Web alert links are rendered strictly by host templates from validated `record.url` values (never free-form URLs authored by the Analyst).
- **Dual-Loop Preference Learning:** Every record/change card exposes `👍 Relevant / 👎 Irrelevant` (+ optional one-line note). M3 records feedback; M7 feeds recent feedback into Analyst scoring and distills recurring patterns into explicit user-editable `PreferenceRule`s (pushing deterministic filters to `$0`).
- **Non-Blocking MCP HITL & Skills (M6):** `ToolRegistry` unifies built-in read tools and connected MCP servers (`stdio` / HTTP+SSE). Any `side_effect: write` proposal becomes a `PendingAction` row; the run finishes cleanly, and execution happens only after explicit user **Approve / Edit / Reject** with audit logging. Portable Markdown+YAML `Skills` back both the template gallery and user-defined skills.

### 3.8 Resilient `LLMRouter` (Zero LangChain, Locked in `ADR-002` + Amendment 1)
- Thin async router on `Pydantic v2` + official `openai.AsyncOpenAI` (`max_retries=0`, plain `float` timeout for `openai>=3` / `httpx2` compatibility) so all retry/failover timing is owned strictly by `LLMRouter`.
- Role-based model chains (`explorer`, `repairer`, `analyst`, `canary`) with ordered failover on `429`, `5xx`, `provider_error` (HTTP 200 error body / empty `choices`), timeout, or truncation (`finish_reason=length` / `stop_reason=max_tokens`), bounded total attempts (`<= chain_len * 2`), **per-call total deadline (`call_deadline_s`)**, per-target circuit breaker with **immediate open on permanent `401`/`402`/`404`**, **async `validator`** with narrow self-correction feedback (only `ModelCorrectableError`/`ValidationError`; infra errors propagate), per-target `extra_body` reasoning budgets, and capability flag for fenced-JSON + Pydantic fallback when a model lacks native structured output.
- **M2b Budget Ledger, Rate Limiter, `Retry-After` & Safety Guards (`A3`, `R7`):**
  - **SQLite reserve-then-settle ledger (`0003_llm_budget.sql`):** `llm_budget_ledger` (`reservation_id`, `scope` [`"source"` | `"global"`], `budget_key`, `reserved_tokens`, `settled_tokens`, `state` [`"reserved"` | `"settled"` | `"expired"` | `"released"`], `created_at`, `day_utc`) plus `model_configs`. Per-source and global daily limit checks + reservation writes execute atomically inside a **single `db.run(...)` transaction** on `db.py`'s single-writer connection (no conflicting manual `BEGIN IMMEDIATE` under PEP 249 `autocommit=False`); day boundaries are strictly **UTC** (`YYYY-MM-DD`).
  - **Conservative crash recovery & usage-less settlement (`R7a`, `R7b`):** Because a crashed process may already have sent a request upstream, startup crash sweep transitions stale `state='reserved'` rows to **`state='expired'`** with `settled_tokens = reserved_tokens` so daily caps are counted conservatively (never under-counted). Attempts that hit the network and fail without provider `usage` (e.g., timeout or dropped connection) settle conservatively to **`estimated_prompt_tokens`** (`0` only if the request never entered the network, e.g., pre-call cancellation/error).
  - **In-memory per-API-key RPM token bucket:** Because v1 is single-process, RPM pacing lives strictly in memory (not SQLite) keyed by API key fingerprint, with an injectable monotonic clock for deterministic L1 tests.
  - **`Retry-After` & pass-2 discipline (`R7e`):** Parses both integer delta-seconds and HTTP-date `Retry-After` headers. On pass-1 `429`, **immediately fail over to the next target in the chain** without sleeping; if `Retry-After` fits within remaining `call_deadline_s`, defer sleeping/retrying that target until pass 2 (only after the rest of the chain is exhausted). If `Retry-After` exceeds remaining `call_deadline_s` or `429` arrives without `Retry-After`, skip that target in pass 2 (fast pass-2 retries apply only to `5xx`, timeout, and connection failures).
  - **Paid-model billing guard (`ADR-002 Amendment 1`, `R7d`):** Enforced **both** at config load AND at **`complete_structured` invoke time** (protecting future M5 UI edits to `model_configs`). By default, non-`fake` targets MUST use `:free`-suffixed model slugs, with a narrow **per-target exemption for loopback `openai_compat` endpoints** (`base_url` host in `127.0.0.1` / `localhost` / `[::1]` such as local Ollama or offline test stubs) so local providers never require disabling the global billing guard. Any remote non-`:free` slug is rejected unless `FAREN_ALLOW_PAID_MODELS=1` is explicitly set in the environment.
  - **API key sourcing & redaction:** In M2, provider API keys load exclusively from `~/.config/faren/.env` / process env (Fernet DB secret storage arrives in M5). A dedicated L1 redaction test verifies synthetic key strings never leak into logs, SSE payloads, `AttemptRecord` telemetry, exception strings, or L2 cassettes.
- Failed and truncated attempts are accounted in token/cost telemetry.

### 3.9 Backend → Frontend SSE Event Contract
Endpoint: `GET /api/events` (optional `?radar_id=...` filter). Every SSE message carries a versioned typed JSON envelope:
```json
{
  "v": 1,
  "event_id": "01J...",
  "ts": "2026-12-09T17:00:00Z",
  "radar_id": "rad_...",
  "source_id": "src_...",
  "run_id": "run_...",
  "type": "system.heartbeat | run.started | fetch.completed | extract.completed | diff.computed | health.changed | explore.updated | graduation.changed | repair.started | repair.completed | analyst.completed | action.pending | run.finished",
  "payload": {}
}
```
- **Nullable IDs, sortable `event_id` & typed discriminated payloads:** `event_id` is a lexicographically time-sortable ULID (enabling M5 replay ordering), and `ts` is a timezone-aware `UtcDatetime`. For `system.heartbeat`, `radar_id`, `source_id`, and `run_id` are `null`, and `payload` carries `{"seq": int, "server_time": ISO-8601}`. Starting in M1a, `SSEEvent` is a Pydantic discriminated union on `type` for all active event types (`system.heartbeat`, `run.started`, `fetch.completed`, `extract.completed`, `diff.computed`, `health.changed`, `run.finished`, plus M2c `explore.updated` and `graduation.changed` where `run_id` may be `null` for session/approval events), generating narrowed TypeScript union types in `src/api/generated.ts`; M4/M6 event types join the union when implemented.
- **Invalidation-Driven UI, Commit-Before-Publish & `Last-Event-ID` policy (M0–M4):** M0–M4 do **not** replay missed historical events on reconnect. **Ordering invariant:** every domain SSE invalidation event MUST be published **only after** its corresponding SQLite transaction has committed (preventing clients from refetching pre-commit stale data). Every run-scoped domain event carries `source_id` and `run_id`; session and graduation events (`explore.updated`, `graduation.changed`) carry `source_id` and optional `run_id` (`null` when emitted outside a monitoring run). The frontend hydrates initial state from REST (`GET /api/sources/{id}`, `GET /api/sources/{id}/records`, `GET /api/sources/{id}/change-events`), treats live SSE events as **invalidation signals** that trigger coalesced targeted REST refetches (never accumulating SSE deltas as sole client state), and performs a full REST refetch upon SSE reconnect so missed disconnect-window changes are never lost. If a subscriber's bounded queue overflows, the server **closes that slow subscriber's stream** (never silently dropping events such as `run.finished`) so the client reconnects and reconciles state from REST. Event replay from SQLite `run_events` is deferred to M5 (Agent X-Ray).

---

## 4. Modular Monolith Layout & SQLite Schema

### 4.1 Backend Modules (`backend/faren/`)
| Module | Responsibility |
|---|---|
| `records/` | `RecordSchema`, canonical key normalization, deterministic diff engine, mass-churn guard, `ChangeEvent` |
| `fetch/` | `FetchPlan` executor, Tier 1 HTTP/Feed + SSRF transport, Tier 3 `browser` client, `SnapshotBundle` store & retention |
| `sandbox/` | `SandboxRunner` ABC, `DockerSandboxRunner`, `LocalTestRunner`, host transport (socket/file per `ADR-001`) |
| `sources/` | Immutable `SourceSpec` versions, Graduation (`probation`) & Health (`canary`/`repair`) state machines, replay shadow runner |
| `agent/` | Single thin host tool-calling loop; Explorer, Repairer, and Analyst role profiles |
| `llm/` | `LLMRouter`, `FakeLLM`, provider adapters, fallback/circuit-breaker, patch structured output |
| `radar/` | Multi-source aggregation, `asyncio` scheduler, change-triggered Analyst orchestration, SSE bus |
| `notify/` | Host-templated Web alerts and Telegram delivery |
| `actions/` | `ToolRegistry`, MCP client manager, `PendingAction` HITL queue, audit log (M6) |
| `skills/` | Built-in & user-defined Skills loader and template gallery backing (M6) |
| `storage/` | SQLite WAL, numbered SQL migrations, Fernet-encrypted `secrets` store |
| `api/` | FastAPI routers, Pydantic DTOs, SSE stream, OpenAPI schema export |

### 4.2 Core SQLite Tables (WAL Mode)
`radars`, `sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`, `run_events`, `llm_budget_ledger`, `model_configs`, `explore_sessions`, `probation_verifications`, `feedback`, `preference_rules`, `skills`, `mcp_servers`, `pending_actions`, `secrets`, `audit_log`.

- **Migration & OpenAPI/Codegen Ownership across Parallel Tracks (`A9`):**
  - `0001_initial.sql` (M0): `schema_migrations` bootstrap.
  - `0002_core_tables.sql` (M1a): `sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`.
  - `M2a`: **no SQLite migrations** and **no OpenAPI/frontend edits**.
  - `0003_llm_budget.sql` (M2b): `llm_budget_ledger`, `model_configs`. **No OpenAPI/frontend edits.**
  - `0004_graduation_explorer.sql` (M2c, starting only after `M1b` + `M2a` + `M2b` merge): 12-step rebuilds of `sources` (`seed_url`, nullable `active_spec_version`, `schema_locked`, `probation_verified_runs`, `probation_required_runs`) and `runs` (adding `'sandbox_unavailable'`), plus `explore_sessions` (`running`, `awaiting_approval`, `approved`, `rejected`, `failed`) and `probation_verifications` (`(source_id, spec_version, record_set_fingerprint)`), plus M2c API routes and regenerated `frontend/openapi.json` / `frontend/src/api/generated.ts`.

---

## 5. Honest 5-Layer Testing & Superpowers Process

### 5.1 Five Test Layers (Zero Fake Greens)
- **L1 (Deterministik Çekirdek — Strict TDD):** Pure `pytest` + `FakeLLM` covering `records/`, diff, mass-churn guard, state machines, SSRF validator, crypto, `LLMRouter` fallback/circuit-breaker, patch application.
- **L2 (Kayıtlı LLM Sözleşmeleri — Contract TDD, `A8`, `n5`):** Recorded real OpenRouter responses stored under `backend/tests/l2_cassettes/*.json` and replayed offline in CI. Each cassette carries a metadata header (`recorded_at`, `model`, `command`) and normalized request payloads (volatile IDs/timestamps stripped; `Authorization` headers and API keys never recorded). In replay mode, a **cassette miss raises a hard error and NEVER falls through to live network**. Cassettes are refreshed **exclusively** via `@pytest.mark.llm_live` (never hand-edited), and any prompt modification must re-record affected cassettes in the same commit. L2 verifies wire/envelope/parser/router contracts; live agent quality is measured separately by L5-lite (`docs/evals/M2-live.md`).
- **L3 (Gerçek Docker Güvenliği — Mocking Forbidden):** Real Docker `@pytest.mark.docker` negative tests (outbound TCP/DNS, RO rootfs, host env/secrets, >64 PIDs, 1 GB OOM, infinite loop timeout). Skips are printed visibly; `0 skipped` required to close Docker milestones.
- **L4 (Yerel Kırılabilir Fixture Sitesi — Zero Internet):** Local FastAPI/HTML/JS fixture app with toggleable modes (`v1` baseline → `v2` content change → `v3` layout break / silent empty drift / key drift) testing HTTP, Playwright, PDF, and drift end-to-end.
- **L5 (Canlı Ajan Eval'i — Measurement):** Live LLM runs against fixture sites measuring graduation rate, repair rate, tokens, and latency (feeds final presentation metrics).

### 5.2 Superpowers Cadence & Design Timing
- **Phase 0:** `brainstorming` → `docs/spec/architecture.md` approved & committed → **Spike 1** & **Spike 2** (parallel worktrees, throwaway branches → `docs/adr/001-*.md` & `docs/adr/002-*.md` committed to `main`; no `writing-plans` for spikes).
- **Per-Milestone Loop (`M0`–`M7`):** `writing-plans` (only next milestone, 10–25 tasks) → **Fable 5.2 plan review** → `using-git-worktrees` (max 2 active worktrees; migrations & lockfiles single-owner) → `subagent-driven-development` + `test-driven-development` (`systematic-debugging` on unexpected reds) → `requesting-code-review` (distinct model) + `receiving-code-review` → `verification-before-completion` (full test output + live demo record) → `impl-validator` (given spec acceptance criteria only; `PASS` required) → `finishing-a-development-branch` → merge & push to `fatihaydost/faren` → update `STATUS.md`.
- **Small-Change Fast Path:** Non-contract fixes `< ~50` lines skip full plan/worktree ceremony (TDD + verification + commit).
- **Brand & Frontend Timing:**
  - **M0:** No visual polish; neutral `tokens.css` CSS variables only.
  - **M1b:** Static design preview checkpoint (`docs/design/M1-live-table.md`) approved by owner → first narrow `design-taste-frontend` pass (Live Table + Change Cards layout, desktop + mobile, zero landing chrome) + wire Set A (`Offset`) semantic tokens & self-hosted `Atkinson Hyperlegible Next` fonts into `tokens.css`.
  - **M5:** Full `design-taste-frontend` polish across Radar + Agent X-Ray + Studio Drawer.

---

## 6. Pre-M0 Spikes & Vertical Milestone Roadmap (`M0`–`M7`)

### Pre-M0 Time-Boxed Spikes (Throwaway Branches → ADRs on `main`)
- **Spike 1 (`docs/adr/001-docker-sandbox-transport.md`, time-box: 1 session):**
  - *Scope:* Prove hardened `--network=none` Docker sandbox (`--cap-drop=ALL`, `--read-only`, UID 1000, `512m`, `64` PIDs, host timeout) + compare Unix-socket broker vs read-only mount + output file transport + run all negative security tests + verify 20-run latency (`p50 <= 2s`, `p95 <= 4s`), zero orphan cleanup, 2-sandbox concurrency semaphore, and peak RAM load with **2 sandboxes + 1 bare Playwright container (`MemAvailable >= 1 GiB`)** (full browser SSRF proxy is built in M4).
  - *Fail/Fallback:* If any negative security test passes or requires `--privileged`/`docker.sock`/host network → stop and document mitigation before M0. If `--no-sandbox` is required inside Chromium, record compensations explicitly in `ADR-001`.
- **Spike 2 (`docs/adr/002-llm-router-patch-protocol.md`, time-box: 1 session):**
  - *Scope:* Define exact `SourceSpec` patch schema; test `LLMRouter` with SDK `max_retries=0` against local 429/5xx/timeout/truncation stub (`<= 2s` failover, circuit breaker, budget guard, atomic `ast.parse` apply, token accounting); run live comparison (full-file extractor replacement vs search/replace blocks — never unified diff) on 2 OpenRouter models × 20 realistic repair trials (`>= 90%` first-try valid apply, `>= 95%` with 1 fix retry, zero truncation at 4096 output tokens).
  - *Fail/Fallback:* If search/replace blocks miss threshold, lock full-extractor replacement in `ADR-002` before M2.

### Core Spine (`M0`–`M3` — Independently Course-Passing)
- **M0 — Walking Skeleton, Core Contracts & CI:**
  - *Scope:* `uv` + `ruff` + `mypy --strict` + `pytest` markers + GitHub Actions/local CI; SQLite WAL + migration runner; core Pydantic contracts (**`SnapshotBundle`, `FetchPlan`, `SourceSpec`, `RecordSchema`, `Expectations`, `Record`, `ChangeEvent`, `HealthMetrics`, `RunResult`, `SSEEvent`, `SandboxRunner` Protocol + `LocalTestRunner`, `LLMRouter` + `FakeLLM`** — deferring `ToolRegistry`/`Skill` to M6); FastAPI bound to `127.0.0.1` + strict localhost `Host`/`Origin` middleware (CORS disabled) + `/api/events` SSE emitting typed `system.heartbeat`; OpenAPI→TS codegen; minimal React shell with neutral `tokens.css` receiving live SSE heartbeat and showing disconnect/reconnect status.
  - *Exit Criteria:* CI green (`ruff`, `mypy --strict`, `pytest L1` with `0 skipped`, frontend typecheck/test/build), localhost `Host`/`Origin` rejection verified, OpenAPI TS types clean with zero codegen diff, React shell displays live `system.heartbeat` ping and reconnects cleanly.
- **M1 — Single-Source LLM-Free Pipeline, Breakable Fixture Site & Live Table (Split into `M1a` Backend + `M1b` Frontend):**
  - *`M1a` Scope (Backend Pipeline & Fixture Site):* Close M0 debts (forbid `float`/`bool` in `record_key`, shared `UtcDatetime` with fixed-width SQLite UTC format, discriminated `ExtractorSpec = BuiltinExtractorRef | ExtractorCode` on `SourceSpec` & `SandboxRequest`, discriminated SSE payload union for M1 types + narrowed TS codegen, `frozen=True` on `SourceSpec`/`SandboxRequest`, prune dead `db.py` `autocommit=True` branch); SQLite migration `0002_core_tables.sql` (`sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`); Tier 1 HTTP/Feed fetcher + full SSRF validator/transport (`httpx` IP pinning with SNI/Host preservation, redirect hop re-validation, startup-only `FetchPolicy.dev_loopback_allow` via literal `ip:port` `FAREN_DEV_LOOPBACK_ORIGINS` rejecting self-port); snapshot bundle store & retention (30 days / latest 50 / pinned protection); standalone deterministic local breakable fixture FastAPI app (`v1` baseline / `v2` content changes / `v3-layout` / `v3-empty` / `v3-keydrift` / `bulk-rotation` / `fetch-error`, mode switch strictly on fixture port); hand-written typed extractor + `BuiltinExtractorRunner` (closed in-code registry, never `importlib` or LLM code); pure deterministic `records/` diff engine (silent baseline, zero-record initial run handling, `track_changes`, `gone` semantics, deterministic mass-churn quarantine with both LLM-free exit paths: non-key match → confirmed key drift → `needs_attention` without alert storm, non-match → single `bulk_summary` → `healthy`, plus `v3-empty` & `v3-layout` → diff skipped, `suspect` with stale records preserved, escalating to `needs_attention` after `N = 3` consecutive suspect runs); M1 health subset (`healthy`/`suspect`/`needs_attention`); single-run orchestrator (manual trigger only—no background scheduler until M3; commit-before-publish SSE ordering; zero LLM proven via `ForbiddenLLM`); REST API (`POST /api/sources/{id}/run` and all writes requiring allowlisted `Origin` derived from `{bind_port, 5173}` + `Content-Type: application/json`, read-only `GET` source/records/change-events) + SSE invalidation events; `L4` end-to-end tests (`@pytest.mark.fixture`, 0 skipped) + local M1 demo launcher.
  - *`M1b` Scope (Brand Tokens & Live Table UI):* Pre-plan static design preview checkpoint (`docs/design/M1-live-table.md`) approved by Fable under owner delegation (owner veto open) before coding; wire Set A (`Offset`) semantic tokens in `tokens.css` (with `#E0304E` non-text contrast guard + `ΔE >= 10` danger separation) and self-hosted `Atkinson Hyperlegible Next` `.woff2` fonts (zero external network calls); React Live Table + Change Feed crafted with narrow `design-taste-frontend` brief (no marketing landing chrome, no scheduler/X-Ray/feedback/manual theme toggle; both Set A themes ship via `prefers-color-scheme` (light default) and every M1b verification step runs in both themes); REST hydration + coalesced SSE invalidation refetch + full reconnect refetch; mobile card-list layout (`>= 44px` tap targets, zero horizontal scroll) verified in Brave (automated MCP), Firefox (`tr-TR`), DevTools mobile, and real phone via `adb reverse`.
  - *Exit Criteria (Full M1):* `L1 + L4` (`@pytest.mark.fixture`) green with `0 skipped` in local + CI; `0` LLM calls enforced via `ForbiddenLLM`; toggling fixture `v1 -> v2` updates Live Table live without refresh; key-drift fixture triggers quarantine → `needs_attention` (`<= 1` user event, prior records kept active); bulk rotation emits one `bulk_summary` event → `healthy`; `v3-empty` and `v3-layout` skip diff → `suspect` with stale badge (escalating to `needs_attention` after 3 consecutive suspect runs, and recovering to `healthy` on return to `v1`); fetch errors never trigger drift; SSE disconnect/reconnect loses zero changes; zero external network requests; desktop + mobile accessibility & visual audit passed.
- **M2 — Hardened Sandbox, `LLMRouter`, Explorer & Replay Graduation (Split into `M2a` + `M2b` + `M2c`):**
  - *`M2a` Scope (Hardened Docker Sandbox & Dispatch — no migrations, no API/UI changes):* Unified `def extract(reader, log)` duck-typed harness (`backend/faren/sandbox/image/harness.py`, excluded from host imports) & AST 2-arg gate (`ADR-002 Amendment 1`); locked-inputs `Dockerfile` (`FROM python:3.12-slim@sha256:...`) + `--require-hashes` `requirements.lock` + explicit build-time license allowlist + `uv run faren sandbox build` + Image ID verification (executing by verified Image ID); pure `build_docker_argv` golden tests matching `ADR-001` verbatim; run-dir permissions (`0700`/`0755`/`0644`/`0666`); host output reader & JSON hardening (`ADR-001` R3); `DockerSandboxRunner` (`timeout`, unconditional `OOMKilled` incl. child-OOM exit `0`, `finally: docker rm -f`, 64 KiB pipe cap, `sandbox_unavailable`); app-wide `asyncio.Semaphore(2)` + instance-scoped startup orphan reaper (containers + stale `run_dir`s) + shutdown cleanup; `DispatchingSandboxRunner` & orchestrator `sandbox_unavailable` handling (no drift); join `DockerSandboxRunner` to the shared 3-runner `SandboxRunner` contract test suite; full L3 real-Docker security suite (`backend/tests/l3_docker/`, 0 skipped) + mandatory GitHub Actions `l3-docker` job.
  - *`M2b` Scope (Real `LLMRouter`, SQLite Budget Ledger & L2 Cassettes — no API/UI changes):* Official `openai.AsyncOpenAI(max_retries=0, timeout=float)` transport + local offline HTTP fault-injection stub; `Retry-After` (seconds + HTTP-date; pass-1 immediate failover, pass-2 wait only if within deadline) & pass-2 `429` discipline; in-memory per-key RPM token bucket with injectable clock; SQLite `0003_llm_budget.sql` (`llm_budget_ledger`, `model_configs`), atomic single-`db.run` reserve-then-settle across concurrent callers, conservative startup crash sweep (`reserved -> expired` counting `reserved_tokens`) + usage-less attempt settlement (`estimated_prompt_tokens`), UTC day boundaries; default `:free` model chains with `extra_body.reasoning` + load-time and invoke-time paid-model guard (with per-target loopback `openai_compat` exemption); full API-key redaction audit; L2 cassette infrastructure (`backend/tests/l2_cassettes/`, hard error on miss) + initial `:free`-guarded recorded contracts.
  - *`M2c` Scope (Explorer, Independent Canary, Replay Graduation & UI — starts after `M1b` + `M2a` + `M2b` merge):* Closed Explorer action union (`inspect` with selector/output caps, `propose_spec` with automatic same-turn sandbox dry-run & host-clamped expectations, `finish`, `give_up`; no `fetch`; 8-turn / 120k total-token / 180s deadline; 12k cleaned initial DOM; untrusted-data framing); preview approval (`explore_sessions.state='awaiting_approval'`) + Schema Lock; AST literal-memorization gate (`>= 8` char non-trivial values) + distinct-record-set `probation (k/2)` (adding `v1b` fixture mode, 0 LLM on unchanged snapshots); independent attribute-preserving DOM canary (`K=5`, raw-text+href grounding, `< 3` inconclusive single retry, key or fingerprint overlap `>= 0.6`, Schema Lock retained on failure); deterministic replay; `0004_graduation_explorer.sql`; Explorer/approval API + UI progress (`Probation 1/2`); L4 end-to-end graduation (`DockerSandboxRunner` + `ForbiddenLLM` on `scripted`); L5-lite live demo report (`docs/evals/M2-live.md`).
  - *Exit Criteria (Full M2):* `L1 + L2 + L3 (0 skipped, local + CI l3-docker) + L4` green; live demo graduates fixture source `exploring -> awaiting_approval -> probation (1/2 -> 2/2) -> scripted` showing token/time collapse to `0` under `ForbiddenLLM`.
- **M3 — Change-Triggered Analyst & Multi-Source Radar:**
  - *Scope:* Multi-source Radar orchestration; Analyst Agent waking *only* on confirmed non-empty diff (zero write tools); cross-source brief + priority scores; `👍/👎` feedback storage; host-templated Web notifications.
  - *Exit Criteria:* Unchanged run costs `0` LLM calls; changed run wakes Analyst and renders synthesized change cards with verified record URLs. *(Course-passing live demo is complete here.)*

### Expansion Layers (`M4`–`M7`)
- **M4 — Resilience: Dedicated `faren-browser`, PDF Tier, Health/Canary & Self-Healing Repair:**
  - *Scope:* Separate `faren-browser` Playwright container (~1 GB cap, host SSRF egress proxy, HTML + captured XHR/JSON, 30-run leak check + crash recovery); sandboxed PDF tier (`pdfplumber`/`pypdfium2`); orthogonal Health state machine + diff quarantine exit paths + LLM canary; Repairer Agent (max 2 attempts, Schema/Key Lock, isolated replay shadow test, `probation -> healthy` and `needs_attention` stale-data path).
  - *Exit Criteria:* `L1–L4` green; toggling fixture to `v3` executes `healthy -> suspect -> confirmed_drift -> repairing -> shadow pass -> probation -> healthy` (and exhausts safely to `needs_attention` on unfixable break).
- **M5 — Agent X-Ray & Manual Hood (Full `design-taste-frontend` Polish):**
  - *Scope:* Full desktop + mobile UI polish; expandable Agent X-Ray drawer (live SSE timeline, graduation meter, token/cost chart); `SourceSpec` version history, diff viewer, manual editor, one-click approve & rollback; Fernet-encrypted Secrets UI; Model/Fallback config; State/Snapshot inspector.
  - *Exit Criteria:* Visual review (desktop + mobile) passed; manual edit + one-click rollback verified end-to-end.
- **M6 — MCP Server Integration, Non-Blocking HITL Queue & User-Defined Skills:**
  - *Scope:* `ToolRegistry` + Python `mcp` SDK client (`stdio`/HTTP+SSE); Analyst emits structured `ActionProposal[]` into `PendingAction` queue; Approve/Edit/Reject execution with audit log; Skills CRUD + import/export backing built-in templates.
  - *Exit Criteria:* End-to-end demo where a detected change creates a pending MCP action card that executes only after user approval.
- **M7 — Preference Learning Loop, Telegram Delivery, Template Gallery & L5 Evals:**
  - *Scope:* Few-shot feedback injection + distillation into user-editable `PreferenceRule`s (deterministic rules pushed to `$0`); Telegram Bot push alerts (host-templated links) + inline `👍/👎`; polished horizontal template gallery (Scholarships/Announcements, Price/Stock, Competitor Catalog, News/Listings); `L5` live eval report.
  - *Exit Criteria:* `L1`–`L5` green; 10-minute end-to-end demo script rehearsed cleanly.
