# M4b Acquisition Tiers — Implementation Plan

- **Worktree / Branch:** `/home/zuko/Projects/faren-m4b` (`m4b/acquisition-tiers`, branched from `main` @ `858c88c`)
- **Spec / ADR:** `docs/spec/architecture.md` (`Approved v1.8`), `docs/adr/001-docker-sandbox-transport.md` (`Amendment 2`), `docs/design/M4b-acquisition-tiers.md`
- **Status:** Locked (`APPROVE` by Fable 5.2 regate; `C1`–`C7`, `D1`–`D6`, `m1`–`m6`, `n1`–`n5` applied)
- **Standing Rules:** Strict TDD (RED → GREEN), `0 skipped` tests, `ruff check` / `ruff format --check` / `mypy --strict`, `tsc --noEmit` / `vitest` / `vite build`, OpenAPI/TS zero-drift, real-browser verification (`TR` + `EN`), `L3 Docker Security` 4/4 CI green, refresh `docs/screenshots/` + `README.md` before closing milestone.

---

## Architecture Summary (All C1–C7 & D1–D6 Invariants Locked)

1. **Tier 2 (`pdf`) — Zero Host PDF Parsing (`m1`, `m3`, `C7`):**
   - `Tier1HttpFetcher` supports `tier in {"static_http", "feed", "pdf"}` with SSRF-pinned fetch, `max_response_bytes` cap, and **mandatory PDF magic bytes** (`b"%PDF-"` within the first `1024` bytes — `Content-Type` alone is insufficient so HTML error pages are rejected cleanly with `FetchError(code="invalid_content_type")`).
   - Untrusted PDF bytes are **never** parsed in the host Python process (`pyproject.toml` has zero PDF library dependencies). Both steady-state extraction and agent-side inspection (`Explorer`, `ProbationCanary`, `HealthCanary`, `Repairer`) run a built-in `pdfplumber` preview extractor strictly inside `--network=none` `DockerSandboxRunner`, cached per session in a bounded 4-entry LRU `PdfPreviewCache` keyed by `(bundle_id, doc_sha256)` and cleared in `finally` (`m3`).
   - **Docker-unavailable PDF preview (`C7`):** If `DockerSandboxRunner` returns `sandbox_unavailable` during PDF preview, `ProbationCanary` and `HealthCanary` return `outcome="inconclusive"` (0 LLM, no false drift), while `Explorer` and `Repairer` fail/settle cleanly with `sandbox_unavailable`.
2. **Tier 3 (`browser`) — `--network=none` + Reversed Dual Unix Sockets (`ADR-001 Amendment 2`, `C3`–`C6`, `D1`–`D2`):**
   - **Zero writable host directories (`C3`):** Host creates and listens on BOTH `<browser_run_dir>/egress.sock` and `<browser_run_dir>/control.sock` (`0666` single-file bind mounts) + RO `<browser_run_dir>/token` (`0444`) inside a `0700` host directory. Container connects OUT to `/run/faren/control.sock` and authenticates with `{"op": "hello", "token": ...}` (`hmac.compare_digest`); host enforces a `16 MiB` response frame limit and strict Pydantic v2 (`extra="forbid"`) response validation.
   - **Mandatory Proxy Budgets & Port Rules (`C6`):** `HostSSRFEgressProxy` validates every HTTP request and HTTPS `CONNECT` via `validate_and_resolve_url` + `FetchPolicy`, restricts ports to `80` (plain HTTP) and `443` (`CONNECT`) plus exact `(ip, port)` pairs in `policy.dev_loopback_allow`, enforces mandatory per-fetch budgets (**`max_requests_per_fetch = 200`**, **`max_bytes_per_fetch = 30 MiB`** counting uploads + responses + CONNECT bytes), per-request (`10 MiB`) & per-tunnel (`25 MiB`) caps, `max_connections = 64`, and idle/total timeouts (`30s` / `60s`). Whenever either socket is recreated, `BrowserFetcher` restarts the container so no bind mount references a stale inode.
   - **Minimal Seccomp & Fallback (`C4`, `C5`, `D1`):** Default `browser_sandbox_mode="sandboxed"` runs with `--init`, `--security-opt=seccomp=<chrome-seccomp.json>` (Docker default base + 4 named additions `clone`/`clone3`/`unshare`/`chroot`, `setns`/`pivot_root` omitted, `socket()` arg0 restricted strictly to `AF_UNIX=1`/`AF_INET=2`/`AF_INET6=10`), and `chromium_sandbox=True`. Explicit opt-in `FAREN_BROWSER_ALLOW_NO_SANDBOX=1` (`browser_sandbox_mode="no_sandbox_fallback"`) **omits** the custom seccomp flag (Docker default seccomp applies), logs `WARNING`, and reports `browser_sandbox_mode` in `GET /api/health`.
   - **BrowserContext Hardening (`D2`):** Fresh `BrowserContext` per fetch (`accept_downloads=False`, `permissions=[]`, `service_workers="block"`, reject non-`http://`/`https://` top-level navigation, abort `image`/`media`/`font`), global `asyncio.Semaphore(1)`, auto-recycle every `25` pages, crash/OOM recovery, and instance-scoped orphan reaping (`faren.browser=1`, `faren.browser.instance=<id>`).
   - **`browser_unavailable` Infrastructure Semantics (`C7`, `n2`):** Handled in `sources/orchestrator.py` by recording existing `RunStatus = "sandbox_unavailable"` (zero migration, error message prefixed `browser_unavailable: ...`; does NOT increment `consecutive_fetch_errors`, does NOT trigger exponential fetch backoff, preserves full schedule interval, `health_state`, and `consecutive_suspect_runs`).
3. **`CapturedXHR` & Bounded Verbatim-GET Tier-3 → Tier-1 Promotion (`C1`, `D3`):**
   - `SnapshotStore.save_bundle` atomically persists up to `16` captured XHR payloads (`<= 1 MiB` each, `<= 4 MiB` total per doc) as `doc_XXX_xhr_YYY.bin` (`run_dir.py` already stages `captured_xhr` into `/in/files/`).
   - Explorer still has **no arbitrary `fetch` tool (`C1`)**: Tier-3→Tier-1 promotion via `promoted_xhr_url` is restricted strictly to a **verbatim `GET` URL already present in the snapshot's `captured_xhr` list**, capped at **1** verification HTTP fetch per proposal; **any candidate whose URL changes host/domain is NEVER fetched before explicit user approval** (dry-run strictly against the already-captured XHR bytes and flagged `domain_changed=True` with target URL shown in preview per `D3`).
4. **`update_fetch_plan` Patch Operation, Secret Guard & Disk-Only Shadow Bundle (`C1`, `C2`, `C7`):**
   - `UpdateFetchPlanOp` added to `patch.py` (max 1 per `SourceSpecPatch`).
   - Autonomous `author="repair"` rejects `update_fetch_plan` whenever:
     - `spec.fetch_plan.secret_header_refs` is non-empty (**`C2`** — zero credentialed path pivoting), OR
     - `new_plan.secret_header_refs` is non-empty/modified, OR
     - `fetch_plan_changes_domain(old_plan, new_plan)` is `True` (**`C1`**).
   - Non-secret same-host `update_fetch_plan` in Repairer triggers at most **2 bounded shadow re-fetches per repair attempt** (`C1`).
   - **Disk-only shadow bundles (`C7`):** Shadow re-fetch writes files ONLY to disk via `SnapshotStore` (NO SQLite `snapshots` row until `_commit_success`!), pinned in memory during the shadow run. On reject/cancel/deleted-source, staged disk files are deleted using M4a-1's commit-verified cleanup pattern so `trigger_manual_repair` (`snapshots[0]`), replay, and retention never observe rejected shadow bundles.
5. **No Database Migration Needed:** `source_specs.spec_json` and `snapshots.manifest_json` already persist full `FetchPlan` (`tier`, `actions`, `pagination`) and `SnapshotDoc.captured_xhr`, and `runs`/`sources` have no `CHECK` constraint blocking `browser_unavailable` error metadata.

---

## Task Breakdown (Zero File Overlap Across Parallel Tracks — `D4`)

### Task 1 [Wave 1 — Track A, `faren-m4b`]: `FetchPlan` Bounds, `FetchedXHR`, `SnapshotStore` XHR Persistence, `Tier1HttpFetcher` PDF Support & `AcquisitionDispatcher`
- **Files:**
  - `backend/faren/sources/models.py` — add `MAX_BROWSER_ACTIONS = 12` cap on `FetchPlan.actions` (preserving existing `tier == "browser"` + `secret_header_refs` rejection).
  - `backend/faren/fetch/http_fetcher.py` — add `FetchedXHR` frozen dataclass, optional `captured_xhr: tuple[FetchedXHR, ...] = ()` on `FetchedDocument`, add `"browser_unavailable"` and `"invalid_content_type"` to `FetchErrorCode`, extend `_SUPPORTED_TIERS` to `{"static_http", "feed", "pdf"}`, enforce mandatory PDF magic bytes (`b"%PDF-"` within first `1024` bytes, `m1`) when `plan.tier == "pdf"`.
  - `backend/faren/fetch/snapshot_store.py` — persist `doc.captured_xhr` atomically as `doc_{idx:03d}_xhr_{xhr_idx:03d}.bin` (`<= 16` items, `<= 1 MiB` each, `<= 4 MiB` total per doc) + add `stage_ephemeral_bundle(...)` helper writing files only to disk (no DB row, `C7`).
  - `backend/faren/fetch/dispatcher.py` — new `AcquisitionDispatcher` implementing `Fetcher` protocol (`fetch_plan(plan) -> list[FetchedDocument]`) + `is_pdf_magic(raw_bytes: bytes) -> bool`.
  - `backend/faren/fetch/__init__.py` — export new symbols.
- **Tests (`backend/tests/test_fetch_pdf_xhr_dispatcher.py`):**
  - `test_fetch_plan_rejects_excess_browser_actions_and_browser_secrets`
  - `test_tier1_pdf_accepts_valid_magic_and_rejects_html_even_with_pdf_content_type`
  - `test_snapshot_store_persists_captured_xhr_and_enforces_count_and_byte_caps`
  - `test_snapshot_store_xhr_roundtrips_through_run_dir_staging`
  - `test_acquisition_dispatcher_routes_tiers_and_raises_browser_unavailable`

### Task 2 [Wave 1 — Track B, separate worktree `faren-m4b-proxy`]: `HostSSRFEgressProxy` (Hardened Unix-Socket HTTP + `CONNECT` Proxy)
- **Files (DO NOT touch `browser/__init__.py` — owned by Task 4):**
  - `backend/faren/browser/egress_proxy.py` — production async Unix-socket proxy:
    - Listens strictly on Unix socket inside caller's `0700` dir (`chmod 0666` on socket file).
    - Handles HTTP/1.1 proxy requests and `CONNECT host:port` (IPv4, DNS, bracketed IPv6).
    - Validates every target via `validate_and_resolve_url(..., policy=policy, resolver=resolver)`; pins resolved IP; overwrites `Host:` header; strips hop-by-hop `Proxy-*` headers; rejects smuggling (`Transfer-Encoding` + `Content-Length`), userinfo, control chars, headers `> 64 KiB` (`431`).
    - **Port policy (`C6`):** plain HTTP port `80` only + exact `(ip, port)` in `policy.dev_loopback_allow`; `CONNECT` port `443` only + exact `(ip, port)` in `policy.dev_loopback_allow`.
    - **Mandatory per-fetch budgets (`C6`):** `begin_fetch_budget(max_requests=200, max_total_bytes=30_000_000)` tracking request count and cumulative upload + response + CONNECT bytes across the fetch (returning `429` / closing tunnel when exhausted), plus `max_connections = 64`, per-response cap (`policy.max_response_bytes`), per-tunnel cap (`25 MiB`), and idle/total timeouts (`30s` / `60s`).
- **Tests (`backend/tests/test_browser_egress_proxy.py`):**
  - `test_proxy_blocks_loopback_private_metadata_nat64_cgnat_and_unlisted_ports`
  - `test_proxy_allows_exact_dev_loopback_origin_and_blocks_wrong_port`
  - `test_proxy_connect_port_allowlist_443_and_dev_loopback_only`
  - `test_proxy_dns_rebinding_pins_validated_ip`
  - `test_proxy_connect_tls_tunnel_via_trustme`
  - `test_proxy_enforces_mandatory_per_fetch_request_and_total_byte_budgets`
  - `test_proxy_rejects_smuggling_oversized_headers_and_caps_concurrency`

### Task 3 [Wave 1 — Track C, separate worktree `faren-m4b-image`]: `faren-browser` Image, Tight Seccomp, Daemon, `config.py`, `image_builder.py` & CLI (`faren browser build`)
- **Files (DO NOT touch `browser/__init__.py` — owned by Task 4):**
  - `backend/faren/browser/image/Dockerfile` — pinned `python:3.12-slim@sha256:...` base, `libatomic1`, pinned `playwright`, Chromium into `/ms-playwright`, license audit, baked-in `/opt/faren-browser/daemon.py`, UID `10001:10001`, `HOME=/tmp`.
  - `backend/faren/browser/image/chrome-seccomp.json` — **exact copy of the empirically verified A2b tight profile (`seccomp-with_chroot_restricted_socket.json`, 282 syscalls, `n1`)**: Docker default base + 4 named additions `clone`/`clone3`/`unshare`/`chroot`; `setns`, `pivot_root`, and `socketcall` explicitly excluded; `socket()` arg0 strictly `AF_UNIX=1`, `AF_INET=2`, `AF_INET6=10`.
  - `backend/faren/browser/image/daemon.py` — self-contained container daemon:
    - Reads bearer token from `/run/faren/token`.
    - Starts local `127.0.0.1:<ephemeral>` TCP→Unix forwarder to `/run/faren/egress.sock`.
    - Launches Playwright Chromium (`chromium_sandbox=True` unless `FAREN_BROWSER_NO_SANDBOX=1`) with `--proxy-server=http://127.0.0.1:<port>`, `--proxy-bypass-list=<-loopback>`, `--disable-gpu`, `--disable-dev-shm-usage`.
    - **Reversed control channel (`C3`):** Connects OUT to `/run/faren/control.sock`, sends `{"op": "hello", "token": ...}`, and loops handling length-prefixed/newline JSON commands (`health`, `fetch`, `shutdown`).
    - **Hardened fresh `BrowserContext` (`D2`):** `accept_downloads=False`, `permissions=[]`, `service_workers="block"`, rejects non-`http://`/`https://` top-level navigations, aborts `image`/`media`/`font`, captures bounded JSON/text XHR (`<= 16`, `<= 1 MiB` each, `<= 4 MiB` total), executes bounded `actions[]` (`wait_for`, `click`, `scroll`, `fill`), closes context in `finally`, tracks pages served for auto-recycle.
  - `backend/faren/browser/config.py` — `BrowserRunnerConfig`, immutable `sha256:...` Image ID resolution (`browser_image_id` / `FAREN_BROWSER_IMAGE_DIGEST`), `FAREN_BROWSER_ALLOW_NO_SANDBOX` explicit opt-in parser, exact `docker run -d` argv builder for BOTH modes (`sandboxed` with `--init` + `--security-opt=seccomp=<chrome-seccomp.json>`, and `no_sandbox_fallback` with `--init` + Docker default seccomp and `-e FAREN_BROWSER_NO_SANDBOX=1` per `C4`!), plus strict Pydantic v2 control protocol models (`BrowserControlRequest`, `BrowserFetchReply` with `extra="forbid"`).
  - `backend/faren/browser/image_builder.py` — builds `faren-browser:<short-sha>`, persists Image ID to `browser_image_id`.
  - `backend/faren/__main__.py` — add `faren browser build` CLI subcommand (`--tag`, `--no-cache`, `--no-persist-id`).
- **Tests (`backend/tests/test_browser_config_and_builder.py`):**
  - `test_browser_docker_argv_golden_sandboxed_mode_with_init_and_minimal_seccomp`
  - `test_browser_docker_argv_golden_fallback_mode_omits_custom_seccomp` (`C4`)
  - `test_chrome_seccomp_json_allows_only_named_additions_and_restricts_socket_domains` (`C5`, `n1`: explicitly asserts `setns`, `pivot_root`, and `socketcall` are absent)
  - `test_browser_control_models_reject_extra_fields_and_invalid_schemes` (`C3`, `D2`)
  - `test_cli_parses_faren_browser_build_flags`

### Task 4 [Wave 2 — `faren-m4b`]: `BrowserFetcher` Lifecycle, Reversed Control Server, Semaphore(1), Crash Recovery & Orphan Reaping
- **Files:**
  - `backend/faren/browser/fetcher.py` — `BrowserFetcher`:
    - Lazy start on first `tier="browser"` fetch (`asyncio.Semaphore(1)` + lifecycle lock).
    - Creates `0700` `browser_run_dir`, writes `0444` random 256-bit `token`, starts `HostSSRFEgressProxy` on `egress.sock` (`0666`) and host control Unix server on `control.sock` (`0666`) — **zero writable host dirs (`C3`)**.
    - Verifies incoming container `hello` token via `hmac.compare_digest` (rejects mismatch and kills container), accepts **at most 1 authenticated container connection per boot (`n5` — closing any subsequent connections immediately)**, and enforces strict **`16 MiB` response frame cap** and Pydantic v2 validation on every reply (`C3`).
    - Resets `HostSSRFEgressProxy` per-fetch budget (`200` reqs / `30 MiB`) at start of each fetch (`C6`).
    - **Socket inode invariant (`C6`):** Recreating either socket always tears down and recreates the container.
    - Auto-recycles container every `recycle_every_pages` (default `25`), recovers cleanly from crash/OOM/timeout (retrying once on unexpected daemon disconnect), maps missing image/Docker daemon to `FetchError(code="browser_unavailable")`.
    - Exposes cached `get_health_status() -> BrowserHealthInfo(available: bool, sandbox_mode: Literal["sandboxed", "no_sandbox_fallback", "unavailable"])` (cached on startup with a short TTL e.g. `30s` + immediate refresh on lifecycle state transitions so a newly built browser image is picked up without restarting Faren, while never shelling out to Docker per `/api/health` burst per `D5`/`n5`!). Logs `WARNING` when `no_sandbox_fallback` is enabled (`D1`).
    - Supports `None`, `UrlTemplatePagination`, and `NextLinkPagination` (resolving next link from rendered HTML, capped by `max_pages`).
    - `reap_orphans()` and `aclose()` with bounded `10s` Docker helper timeouts.
  - `backend/faren/browser/__init__.py` — single owner exporting all browser package symbols (`D4`).
- **Tests (`backend/tests/test_browser_fetcher_l1.py`):**
  - `test_browser_fetcher_serializes_concurrent_fetches_via_semaphore_1`
  - `test_browser_fetcher_rejects_wrong_hello_token_and_oversized_control_reply` (`C3`)
  - `test_browser_fetcher_auto_recycles_at_page_limit_and_restarts_on_socket_rebind` (`C6`)
  - `test_browser_fetcher_recovers_from_daemon_crash_and_reaps_instance_orphans`
  - `test_browser_fetcher_returns_browser_unavailable_and_caches_health_status` (`D1`, `D5`)

### Task 5 [Wave 2 — `faren-m4b`]: Sandboxed PDF Preview (`PdfPreviewCache`) & XHR Inspector
- **Files:**
  - `backend/faren/agent/pdf_preview.py` — built-in `ExtractorCode` preview script run strictly inside `SandboxRunner` (`DockerSandboxRunner` in prod — zero host `pdfplumber` import!), bounded session `PdfPreviewCache` (max 4 entries, thread-safe LRU keyed by `(bundle_id, doc_sha256)`, cleared in `finally` per `m3`), returns `CleanedDomResult` or raises `PdfSandboxUnavailableError` when `sandbox.status == "sandbox_unavailable"` (`C7`).
  - `backend/faren/agent/dom_inspector.py` — add `is_pdf_document(doc: SnapshotDoc) -> bool`, `format_captured_xhr_summary(reader, *, max_chars=3_000) -> str | None`, and `inspect_captured_xhr(reader, *, doc_index, xhr_index, text_range) -> str` (all delimiter-framed in `UNTRUSTED_SNAPSHOT_DATA`).
- **Tests (`backend/tests/test_pdf_preview_and_xhr_inspect.py`):**
  - `test_pdf_preview_runs_inside_sandbox_caches_by_bundle_sha_and_escapes_delimiters`
  - `test_pdf_preview_raises_sandbox_unavailable_when_docker_stopped` (`C7`)
  - `test_xhr_summary_and_inspect_captured_xhr_enforce_bounds_and_untrusted_framing`

### Task 6 [Wave 1 — Track A, `faren-m4b`]: `UpdateFetchPlanOp` & Domain/Secret Guards (`patch.py`)
- **Files:**
  - `backend/faren/sources/patch.py`:
    - Add `UpdateFetchPlanOp(op="update_fetch_plan", fetch_plan: FetchPlan)` to `PatchOperation` union (max 1 per `SourceSpecPatch`).
    - Add `fetch_plan_changes_domain(old_plan: FetchPlan, new_plan: FetchPlan) -> bool`.
    - In `apply_patch_operations(..., author="repair", allow_domain_change=False)`:
      - When `author in {"repair", "explore"}` and `spec.fetch_plan.secret_header_refs` is non-empty -> **unconditionally reject `UpdateFetchPlanOp`** (`C2`).
      - Always reject adding/modifying `secret_header_refs` via `UpdateFetchPlanOp` (`C2`).
      - Reject `fetch_plan_changes_domain == True` unless `allow_domain_change=True` (`C1`).
      - Enforce `max_pages <= 10` and `len(actions) <= 12` on agent-authored `update_fetch_plan`.
- **Tests (`backend/tests/test_patch_update_fetch_plan.py`):**
  - `test_update_fetch_plan_allows_same_host_tier_and_actions_update`
  - `test_update_fetch_plan_rejects_any_patch_on_secret_header_source` (`C2`)
  - `test_update_fetch_plan_rejects_domain_change_and_cross_domain_pagination_unless_approved` (`C1`)
  - `test_update_fetch_plan_rejects_duplicate_ops_and_clamps_limits`

### Task 7a [Wave 2 — `faren-m4b`]: Explorer Multi-Tier (`pdf` / `browser` / Verbatim-GET XHR Promotion) & `ExploreService` (`D4`)
- **Files:**
  - `backend/faren/agent/expectations.py` — extend `build_clamped_fetch_plan(seed_url, *, tier="static_http", actions=None)`.
  - `backend/faren/agent/models.py` — add `xhr_index: int | None = None` to `InspectAction`, optional `promoted_xhr_url: str | None = None` on `ProposeSpecAction`, and `fetch_tier: FetchTier` + `domain_changed: bool = False` + `candidate_seed_url: str | None = None` on `ExploreCandidateSpecSummary`.
  - `backend/faren/agent/explorer.py`:
    - Inspect PDF via `inspect_pdf_via_sandbox` (with session `PdfPreviewCache` cleared in `finally`, failing cleanly on `sandbox_unavailable` per `C7`) and include `pdfplumber`/`pypdfium2` guidance in prompt when `tier == "pdf"`.
    - For `tier == "browser"`, include `format_captured_xhr_summary`, support `inspect(xhr_index=...)`, instruct non-destructive content-loading `click` actions only (`m6`), and handle `promoted_xhr_url` strictly per **`C1`**:
      - Must be a **verbatim `GET` URL present in `snapshot.documents[0].captured_xhr`** (reject arbitrary URLs as `ModelCorrectableError`!).
      - If same-host: perform at most **1** verification `static_http` fetch per proposal (`fetcher.fetch_plan`) and dry-run extractor against it.
      - If cross-host (`domain_changed=True`): **NEVER fetch before user approval (`C1`)** — dry-run extractor directly against the already-captured XHR body and surface `domain_changed=True` + exact target URL in Preview Approval (`D3`).
  - `backend/faren/agent/service.py` — accept optional `fetch_tier: FetchTier | None = None`; on `fetch_tier=None` ("auto"), detect PDF magic bytes (`is_pdf_magic`) after initial HTTP fetch and auto-upgrade `FetchPlan.tier = "pdf"`.
- **Mandatory Tests (`backend/tests/test_agent_explorer_m4b.py`):**
  - `test_explorer_auto_detects_pdf_and_uses_sandboxed_pdf_preview`
  - `test_explorer_pdf_fails_cleanly_when_sandbox_unavailable` (`C7`)
  - `test_explorer_browser_promotes_verbatim_same_host_get_xhr_with_single_verify_fetch` (`C1`)
  - `test_explorer_rejects_arbitrary_non_xhr_or_post_promoted_url` (`C1`)
  - `test_explorer_cross_domain_xhr_never_fetches_pre_approval_and_sets_domain_changed` (`C1`, `D3`)

### Task 7b [Wave 2 — `faren-m4b`]: Probation Canary & Health Canary PDF Sandbox Preview + XHR Grounding (`D4`)
- **Files:**
  - `backend/faren/agent/canary.py` — use `inspect_pdf_via_sandbox` for PDF documents (returning `inconclusive` with `0` LLM calls on `PdfSandboxUnavailableError` per `C7`); append bounded XHR JSON text to grounding corpus when `captured_xhr` is present.
  - `backend/faren/agent/health_canary.py` — use `inspect_pdf_via_sandbox` for PDF documents (returning `inconclusive` with `0` LLM calls on `PdfSandboxUnavailableError` per `C7`); include XHR JSON summary in health grounding context.
- **Mandatory Tests (`backend/tests/test_agent_canaries_m4b.py`):**
  - `test_probation_canary_grounds_pdf_via_sandbox_and_returns_inconclusive_when_docker_down` (`C7`)
  - `test_health_canary_grounds_pdf_via_sandbox_and_returns_inconclusive_when_docker_down` (`C7`)
  - `test_canaries_ground_records_extracted_from_browser_captured_xhr`

### Task 7c [Wave 2 — `faren-m4b`]: Repairer `update_fetch_plan` + Disk-Only Shadow Re-Fetch & Orchestrator `browser_unavailable` (`C1`, `C2`, `C7`, `D4`)
- **Files:**
  - `backend/faren/agent/repairer.py`:
    - Expose `UpdateFetchPlanOp` in Repairer prompt & closed action union (explicitly stating same-host only, forbidden on secret-header sources, non-destructive `click` only `m6`, `pdfplumber`/`browser` guidance).
    - Enforce `max_shadow_fetches_per_attempt = 2` (`C1`).
    - When candidate patch modifies `fetch_plan`: execute bounded shadow re-fetch via `AcquisitionDispatcher` within remaining deadline, stage **disk-only** shadow bundle via `SnapshotStore.stage_ephemeral_bundle` (NO SQLite `snapshots` row yet, pinned in memory during shadow run), run shadow extractor + D3/p2 gates against it, and **only inside `_commit_success`** insert the `snapshots` row; clean up staged disk files on reject/cancel/deleted-source using M4a-1's commit-verified cleanup pattern (`C7`).
    - Handle `PdfSandboxUnavailableError` cleanly without false drift/patch; close M4a-2 minor `m4` (`TimeoutError` counts as `llm_calls += 1`).
  - `backend/faren/sources/orchestrator.py`:
    - Handle `FetchError(code="browser_unavailable")` like `sandbox_unavailable` (`C7`): persist infrastructure run status without incrementing `consecutive_fetch_errors`, without applying exponential fetch backoff (next schedule uses full interval), preserving `health_state` and `consecutive_suspect_runs`.
- **Mandatory Tests (`backend/tests/test_agent_repairer_and_orchestrator_m4b.py`):**
  - `test_repairer_upgrades_static_to_browser_via_update_fetch_plan_and_disk_only_shadow_bundle` (`C1`, `C7`)
  - `test_repairer_rejected_shadow_bundle_never_appears_in_snapshots_table_or_manual_repair` (`C7`)
  - `test_repairer_caps_shadow_refetches_at_2_per_attempt_and_blocks_secret_or_cross_domain_plan` (`C1`, `C2`)
  - `test_orchestrator_treats_browser_unavailable_like_sandbox_unavailable_no_backoff_no_drift` (`C7`)

### Task 8 [Wave 2 — `faren-m4b`]: App Lifespan, REST API DTOs, Shutdown Order & OpenAPI/TS Sync (`D1`, `D4`, `D5`)
- **Files:**
  - `backend/faren/api/dto.py` — optional `fetch_tier: FetchTier | None = None` on `ExploreStartRequest`; `fetch_tier: FetchTier | None = None` on `SourceSummaryDTO`, `SourceDetailDTO`, `ExploreCandidateSpecSummaryDTO`; `domain_changed: bool = False` & `candidate_seed_url: str | None = None` on `ExploreCandidateSpecSummaryDTO`; `browser_available: bool = False` & `browser_sandbox_mode: Literal["sandboxed", "no_sandbox_fallback", "unavailable"] = "unavailable"` on `HealthResponse` (`D1`, `D5`).
  - `backend/faren/api/sources_router.py` — wire `fetch_tier`, `domain_changed`, `candidate_seed_url` across explore/source endpoints.
  - `backend/faren/api/app.py`:
    - Instantiate `BrowserFetcher` + `AcquisitionDispatcher`, wire into `Orchestrator`, `ExploreService`, `RepairerService`.
    - Populate cached `browser_available` & `browser_sandbox_mode` at startup (zero Docker subprocess calls inside `GET /api/health` handler per `D5`!).
    - Startup: `browser_fetcher.reap_orphans()`.
    - **Full exact shutdown sequence (`D4`, `n3` — preserves `C9 + n7` order verbatim with `BrowserFetcher` inserted right before `DockerSandboxRunner`):** `1. RadarScheduler` → `2. RadarBatchService + AnalystService + RepairerService` → `3. ExploreService` → `4. EventBus` → `5. BrowserFetcher` → `6. DockerSandboxRunner` → `7. LLMRouter transports` → `8. Database`.
  - Regenerate `frontend/openapi.json` and `frontend/src/api/generated.ts` (zero drift).
- **Tests (`backend/tests/test_api_m4b_wiring.py`):** API validation, DTO fields, cached `/api/health` `browser_available`/`browser_sandbox_mode` (proving 0 Docker calls per health request), shutdown order test, OpenAPI drift check.

### Task 9 [Wave 2 — `faren-m4b`]: Calm Bilingual (`TR / EN`) Frontend UI (`docs/design/M4b-acquisition-tiers.md`, `D3`, `D5`)
- **Files:**
  - `frontend/src/api/sourcesClient.ts`, `frontend/src/hooks/useSourceMonitor.ts` (expose `browserAvailable` from `/api/health`).
  - `frontend/src/components/ExploreCreatePanel.tsx` — optional acquisition mode `<select>` (`44px`), disabling `"browser"` with calm bilingual explanation when `browserAvailable === false` (`D5`).
  - `frontend/src/components/SourceHeader.tsx` & `frontend/src/components/ExploreWorkspace.tsx` — subtle quiet `Tarayıcı`/`Browser` or `PDF` indicator (omitted for default `static_http`), plus `domain_changed` preview warning explicitly showing `candidate_seed_url` (`D3`).
  - `frontend/src/lib/recordView.ts` — localize `browser_unavailable` & `invalid_content_type` in `TR` and `EN`.
  - `frontend/src/styles/app.css` — Offset tokens only, `>= 44px` controls, 0 inline styles.
- **Tests:** extend `ExploreWorkspace.test.tsx`, `i18n.test.tsx`, `App.test.tsx` (both `TR` and `EN`, `0` leaks, disabled-browser state, `domain_changed` target URL display).

### Task 10 [Wave 3 — `faren-m4b`]: Breakable Fixture Extensions (SPA + PDF), Real-Docker L3 + L4 Suites & CI `l3-docker` (`m2`, `m4`, `C5`, `D1`)
- **Files:**
  - `backend/faren/testing/fixture_app.py` — add `/spa-announcements` + `/api/spa-announcements`, mode `v3_spa_migration` on `/announcements` (static HTML → empty JS SPA shell), `/announcements.pdf` generated via pure-Python minimal PDF byte builder (zero host PDF dependency per `m2`, supporting `v1` & `v2`), and `/ssrf-trap` on separate port.
  - `backend/tests/l3_docker/test_l3_browser_security.py` (`@pytest.mark.docker`, `0 skipped`!):
    1. Direct TCP from `faren-browser` to `1.1.1.1:80`, gateway `172.17.0.1:80`, and host loopback ports -> all blocked.
    2. Rendered page SSRF (`<img>`, `fetch()`, `WebSocket`, HTTP redirect) to `169.254.169.254`, `10.0.0.1`, non-allowlisted loopback port, and non-80/443 `CONNECT` port -> all blocked `403` at Host SSRF Proxy; trap receives `0` hits.
    3. Wrong/missing bearer token on reversed `control.sock` rejected; token absent from `docker inspect`; zero writable host directories mounted (`C3`).
    4. `docker inspect` attributes verified (`NetworkMode=none`, `Init=true`, `ReadonlyRootfs=true`, `CapDrop=[ALL]`, `no-new-privileges`, UID `10001`, `Memory=1GiB`, `PidsLimit=256`); asserts & reports active `browser_sandbox_mode` (`sandboxed` required locally per `D1`; negative syscall test inside container proving `mount`, `ptrace`, `bpf`, `keyctl`, `io_uring_setup`, `userfaultfd`, and `socket(AF_NETLINK)` all fail with `EPERM` per `C5`!).
    5. **30-run leak check + auto-recycle (`recycle_every_pages=10`) + mid-run `docker kill` crash recovery** -> clean recovery, bounded RSS, **`0` orphan `faren.browser=1` containers**.
    6. Sandboxed `tier="pdf"` L3 test (`pdfplumber` + `pypdfium2` on valid and corrupt PDF bytes inside `faren-sandbox`, zero host crash).
  - `backend/tests/test_l4_m4b_acquisition_tiers.py` (`@pytest.mark.fixture` + `@pytest.mark.docker`, `0 skipped`):
    1. End-to-end `tier="pdf"` (`v1` -> `v2` PDF diff, zero host PDF parsing).
    2. End-to-end `tier="browser"` SPA + XHR capture + sandbox extraction + diff.
    3. End-to-end Tier-3 → Tier-1 verbatim-GET XHR promotion (`$0` HTTP JSON checks).
    4. End-to-end static → SPA self-healing (`v3_spa_migration` -> Health Canary -> Repairer `update_fetch_plan(tier="browser")` + disk-only shadow re-fetch -> `v2` `probation` -> `healthy`).
  - `.github/workflows/ci.yml` — update `l3-docker` job (`timeout-minutes: 15`, `m4`) to build & cache `faren-browser` using Docker Buildx / GitHub Actions cache keyed on `hashFiles('backend/faren/browser/image/**')`, empirically verifying `sandboxed` vs `FAREN_BROWSER_ALLOW_NO_SANDBOX=1` on `ubuntu-latest` and running all `@pytest.mark.docker` tests with `0 skipped`.

### Task 11 [Wave 3 — `faren-m4b`]: Live OpenRouter `:free` + Real Docker Eval (`docs/evals/M4b-live.md` & `.results.json`, `m5`)
- Run live OpenRouter `:free` + real `faren-browser` + real `faren-sandbox` eval covering PDF Explore→Scripted, Browser SPA Explore→XHR promotion, and Static→SPA self-healing (`v3_spa_migration`), recording raw JSON metrics, honest easiest-scenario disclosure, and any failure/fallback paths (`m5`), 0 secrets/home paths.

### Task 12 [Wave 3 — `faren-m4b`]: Real Browser Audit (`TR` + `EN`), README/Screenshot Refresh (`D6`), Fable & Opus Reviews
- Brave CDP (`1440×900` & `360×800`, Light/Dark, `TR` & `EN`) + Firefox hydrated verification (`0` console errors, `0` external URLs, `0` overflow, `0` controls `<44px`, `0` jargon/Turkish leaks).
- Refresh `docs/screenshots/` and `README.md` (marking `M4b` Complete, adding `uv run faren browser build` prerequisite note ~1 GB per `D6`, and showcasing multi-tier acquisition).
- Full local gates (`0 skipped`), parallel Fable 5.2 final review + Opus 5.5 `impl-validator` + CI `4/4` green → `--no-ff` merge to `main` → update `STATUS.md` & `zukoOS`.

---

## Execution Parallelism Plan (Herdr Worktrees — Zero Shared Files)
- **Wave 1 (Parallel):**
  - Track A (`faren-m4b`): Task 1 (`sources/models.py`, `fetch/*`) + Task 6 (`sources/patch.py`).
  - Track B (`faren-m4b-proxy`): Task 2 (`browser/egress_proxy.py` + `tests/test_browser_egress_proxy.py`).
  - Track C (`faren-m4b-image`): Task 3 (`browser/image/*`, `browser/config.py`, `browser/image_builder.py`, `__main__.py`, `tests/test_browser_config_and_builder.py`).
- **Wave 2 (Sequential on `faren-m4b` after Wave 1 merges):**
  - Task 4 (`browser/fetcher.py`, `browser/__init__.py`) + Task 5 (`pdf_preview.py`, `dom_inspector.py`) → Task 7a → Task 7b → Task 7c → Task 8 → Task 9.
- **Wave 3:**
  - Task 10 (Fixture + L3/L4 + CI) → Task 11 (Live `:free` eval) → Task 12 (Browser audit, README/screenshots, Fable + Opus, merge).
