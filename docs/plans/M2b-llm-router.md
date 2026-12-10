# M2b: Real `LLMRouter`, SQLite Budget Ledger & L2 Cassettes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Faren's production OpenAI-compatible async `LLMRouter` transport (`openai.AsyncOpenAI`, `max_retries=0`), `Retry-After` + pass-2 `429` discipline, in-memory per-API-key RPM token bucket, SQLite migration `0003_llm_budget.sql` (`llm_budget_ledger` + `model_configs`) with conservative crash recovery, load-time and invoke-time `:free` paid-model guard, API-key redaction guarantees, and offline L2 cassette infrastructure with real `:free`-recorded contracts.

**Architecture:** `OpenAICompatTransport` implements the existing `LLMTransport` protocol directly over `openai.AsyncOpenAI(max_retries=0, timeout=float)` (zero LangChain), translating HTTP status/timeout/connection/`Retry-After`/HTTP-200-error/SSE-truncation cleanly into `RawLLMOutcome` / `TransportError`. `SqliteTokenBudgetStore` enforces both per-source and global UTC daily token limits atomically inside a single `Database.run(...)` transaction, counting `reserved + settled + expired` (excluding `released`) and sweeping crashed `reserved` rows conservatively to `expired` on startup. `KeyedRpmLimiter` paces requests per API-key fingerprint in memory. `CassetteTransport` records normalized secret-free JSON cassettes strictly under `@pytest.mark.llm_live` and raises hard `CassetteMissError` on offline replay misses.

**Tech Stack:** Python 3.12+, `uv`, `ruff`, `mypy --strict`, Pydantic v2, official `openai` async SDK, `sqlite3` WAL (`faren.storage.db.Database`), `starlette`/`uvicorn` (local offline fault-injection stub server, zero extra deps).

**Spec:** `docs/spec/architecture.md` (Approved v1.4, §3.8, §4.2, §5.1, §6 M2b), `docs/adr/002-llm-router-patch-protocol.md` (including Amendment 1).

## Global Constraints

- **Scope boundary (`A9`):** M2b owns `backend/faren/llm/`, `backend/faren/storage/migrations/0003_llm_budget.sql`, `backend/tests/l2_cassettes/`, and `pyproject.toml` (`openai` dep). M2b adds **zero** API routes and **zero** OpenAPI (`frontend/openapi.json`) or frontend (`frontend/`) edits. (If M2b executes after M2a merges, Task 9 also hooks startup `expire_stale_reservations` into `backend/faren/api/app.py` without changing any routes/DTOs.)
- **Paid-model safety guard (`A3`, `R7d`, `B-R1`, ADR-002 Amendment 1):** Enforced at **both** config load AND `LLMRouter.complete_structured` invoke time:
  - `provider == "fake"` is always allowed.
  - `provider == "openai_compat"` with a loopback `base_url` host (`127.0.0.1`, `localhost`, `[::1]`) is allowed per target without setting `FAREN_ALLOW_PAID_MODELS`.
  - Remote `provider == "openai_compat"` ALWAYS requires `FAREN_ALLOW_PAID_MODELS=1` (even if the model name ends with `:free` — `B-R1a`!).
  - `provider == "openrouter"` (default `https://openrouter.ai/api/v1` or explicit `openrouter.ai` host) is allowed by default ONLY when `target.model.endswith(":free")` AND `target.extra_body` contains neither a `route` override (`"route"` key) nor any non-`:free` slug inside `extra_body["models"]` (`B-R1b`!); any paid slug or `route` override requires `FAREN_ALLOW_PAID_MODELS=1`.
- **Single async `TokenBudgetStore` & conservative ledger (`A3`, `R7a–c`, `B-R2`, Fable Note #3):** `LLMRouter` holds ONE async `TokenBudgetStore` Protocol (`InMemoryTokenBudgetStore` for L1/M0 and `SqliteTokenBudgetStore` for persistence); check + reserve for both `scope="source"` and `scope="global"` runs in one `db.run(...)` transaction; day boundaries are UTC (`YYYY-MM-DD`) and settlement ALWAYS posts to the reservation's original `day_utc` (crossing `23:59:59Z -> 00:00:01Z` charges the reservation day); daily spend equals `SUM(reserved + settled + expired)` and EXCLUDES `released`; every reservation settles (`estimated_prompt_tokens` if network reached, even on `CancelledError`/timeout) or releases (pre-network only) inside `try`/`finally`; startup crash sweep marks stale `reserved -> expired` with `settled_tokens = reserved_tokens` and prunes settled/expired rows older than `30` days (`b4`).
- **SDK floor (`B-R3`):** Pin `openai>=3.0.0` (matching spec §3.8 & ADR-002's verified `openai>=3` / `httpx2` stack) with plain `float` timeout and conditional `httpx2` timeout exception handling.
- **Secret redaction (`A3`, `b1`):** API keys load strictly from `~/.config/faren/.env` or process env; `SecretRedactionFilter` installs at **handler / log-record-factory** level (not just parent logger!) so child loggers (`openai._base_client`, `httpx._client`) are scrubbed too; synthetic API keys MUST NEVER appear in logs, SSE payloads, `AttemptRecord` telemetry, exception messages, or L2 cassettes.
- **L2 cassette discipline (`A8`, `n5`, `b6`, `b7`):** Never hand-edit cassettes; every cassette stores header `recorded_at`, `model`, `command` and ZERO `Authorization` headers; replay misses raise `CassetteMissError` (never hit live network); running `-m llm_live` without `FAREN_RECORD_L2_CASSETTES=1` fails explicitly instead of skipping (`0 skipped`).
- **Overnight live billing authorization & cap (`B2`, `b7`):** Owner explicitly populated `~/.config/faren/.env` with OpenRouter credentials and requested overnight M2 progression; Opus B2 authorizes live `@pytest.mark.llm_live` cassette recording strictly with `:free` guard active (`FAREN_ALLOW_PAID_MODELS` unset), synthetic fixture prompts only, and an explicit `<= 200_000` global daily token cap.

## Review Focus

1. **`openai>=3` / `httpx2` timeout & error compatibility (`ADR-002` §2.4.1):** Always pass plain `float` timeout (never `httpx.Timeout`), and catch timeout exceptions across `openai.APITimeoutError`, `httpx.TimeoutException`, `TimeoutError`, and `httpx2` (when installed) so timeouts fail over instead of crashing `LLMRouter` (pinned in Task 1).
2. **`Retry-After` pass-1 failover vs pass-2 wait & HTTP-date parsing (`R7e`):** Pass-1 `429` with `Retry-After: 0.2` MUST immediately try Target 2 (0s sleep) rather than blocking on Target 1; only in pass 2 (when Target 2 also failed) does it sleep `0.2s` if within remaining `call_deadline_s`, while `Retry-After: 120` with `30s` deadline skips Target 1 completely without sleeping (pinned in Task 2).
3. **20-way concurrent SQLite budget race & `released` exclusion (`R7a–c`, Fable Note #3):** 20 simultaneous coroutines attempting reservations exceeding daily cap MUST NEVER allow total `reserved + settled + expired` above `daily_limit`, AND `released` pre-network rows MUST NOT consume daily quota while `expired` crash rows MUST (pinned in Task 4).
4. **Invoke-time `:free` guard bypass via mutated/DB-loaded `model_configs` (`R7d`):** Even if a non-`:free` target is injected or loaded from SQLite `model_configs` after startup, `complete_structured` MUST reject it BEFORE touching the network unless `FAREN_ALLOW_PAID_MODELS=1` or target is loopback `openai_compat` (pinned in Task 5 & Task 6).
5. **Secret leakage through provider error bodies / tracebacks / cassette headers (`A3`):** When an upstream 401/500 error body echoes back the Bearer token or `sk-or-v1-...` key, `OpenAICompatTransport`, `LLMRouter`, logging filter, and `CassetteTransport` MUST scrub it before storing in `AttemptRecord`, exceptions, logs, or cassette files (pinned in Task 1, Task 7 & Task 8).

---

### Task 1: Add `openai` SDK, Offline HTTP Fault-Injection Stub Server & `OpenAICompatTransport` (`ADR-002` §2.4.1)

**Files:**
- Modify: `pyproject.toml`, `uv.lock`
- Create: `backend/faren/llm/redaction.py`
- Create: `backend/faren/llm/openai_transport.py`
- Create: `backend/tests/support/__init__.py`
- Create: `backend/tests/support/llm_stub_server.py`
- Test: `backend/tests/test_llm_openai_transport.py`

**Interfaces:**
- Consumes: `LLMTransport`, `RawLLMOutcome`, `TransportStatusError`, `TransportRateLimitError`, `TransportTimeoutError`, `TransportConnectionError`, `TransportProviderError` (`faren.llm.router`); `ModelTarget` (`faren.llm.models`).
- Produces:
  - `redact_secrets(text: str, secrets: Iterable[str]) -> str`, `SecretRedactionFilter(logging.Filter)`, and `install_secret_redaction_on_handler(handler, secrets)` / `install_log_record_redaction(secrets)` in `backend/faren/llm/redaction.py` (`b1` — scrubs child loggers too!).
  - `OpenAICompatTransport` implementing `LLMTransport` in `backend/faren/llm/openai_transport.py`:
    - Uses `openai.AsyncOpenAI(api_key=..., base_url=..., max_retries=0, timeout=float(timeout_s))` (verifiably `max_retries == 0`, plain `float` timeout, `openai>=3` per `B-R3`; non-streaming only in M2b per `b5` — YAGNI).
    - Passes `extra_body=target.extra_body or None` and omits `response_format` when `None`.
    - Maps HTTP `429` to `TransportRateLimitError` (Task 2 wires `Retry-After` header parsing), `5xx`/`4xx` to `TransportStatusError`, timeouts across `openai.APITimeoutError`, `httpx.TimeoutException`, `TimeoutError`, and conditionally imported `httpx2.TimeoutException` (`B-R3`) to `TransportTimeoutError`, connection errors to `TransportConnectionError`.
    - Detects HTTP `200` error bodies (`error` field) and empty `choices` -> `RawLLMOutcome(provider_error=...)`.
    - Detects truncation via `finish_reason="length"` and gateway `stop_reason="max_tokens"`.
    - Normalizes `reasoning_tokens` from `usage.completion_tokens_details.reasoning_tokens` when present.
    - Scrubs target `api_key` from every raised `TransportError` message.
  - `FaultInjectionLLMStub` in `backend/tests/support/llm_stub_server.py`: real local `127.0.0.1:<ephemeral>` HTTP `/v1/chat/completions` server (built on `starlette` + `uvicorn` pre-bound socket) queuing scripted responses (200 JSON, 200 error body, 200 empty choices, 200 truncated `finish_reason="length"` / `stop_reason="max_tokens"`, 429 + optional `Retry-After`, 500/503, 401/402/404, delayed sleep) and recording exact received HTTP requests + headers.

- [ ] **Step 1: Add `openai>=3.0.0` (`B-R3`) to `pyproject.toml` and lock with `uv lock`**
  Run: `uv add "openai>=3.0.0"` and record locked version. Verify `uv run python -c "import openai; print(openai.__version__)"`.

- [ ] **Step 2: Write failing offline stub-server tests covering all wire behaviors**
  - Create `backend/tests/test_llm_openai_transport.py`:
    - `test_openai_transport_enforces_max_retries_zero_and_single_http_call_on_429`
    - `test_openai_transport_maps_500_503_401_402_404_and_timeout_and_connection_error_including_httpx2_fallback` (`B-R3`: exercises real timeout AND tests conditional `httpx2` absent/present branch!)
    - `test_openai_transport_detects_http_200_error_body_and_empty_choices_as_provider_error`
    - `test_openai_transport_detects_truncation_via_finish_reason_length_and_stop_reason_max_tokens` (`b5`)
    - `test_openai_transport_forwards_extra_body_omits_response_format_when_none_and_redacts_api_key`

- [ ] **Step 3: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_llm_openai_transport.py -v`
  Expected: FAIL.

- [ ] **Step 4: Implement `redaction.py`, `openai_transport.py`, and `llm_stub_server.py`**
  Ensure client reuse/closing cleanly (`async def aclose(self) -> None`) and zero `httpx.Timeout` object usage (plain `float` only).

- [ ] **Step 5: Run tests & static checks**
  Run: `uv run pytest backend/tests/test_llm_openai_transport.py -v -rs && uv run mypy --strict backend && uv run ruff check .`
  Expected: PASS (`0 skipped`).

- [ ] **Step 6: Commit**
  `git commit -m "feat(llm): add OpenAICompatTransport, secret redaction helper, and offline HTTP fault stub"`

---

### Task 2: `Retry-After` Parser & Pass-2 `429` Discipline in `LLMRouter` (`A3`, `R7e`)

**Files:**
- Create: `backend/faren/llm/rate_limit.py`
- Modify: `backend/faren/llm/openai_transport.py` (delegate `Retry-After` parsing to `parse_retry_after`)
- Modify: `backend/faren/llm/router.py`
- Test: `backend/tests/test_llm_rate_limit.py`

**Interfaces:**
- Consumes: `LLMRouter`, `TransportRateLimitError` (`faren.llm.router`).
- Produces:
  - `parse_retry_after(value: str | None, *, now_utc: datetime | None = None) -> float | None` in `backend/faren/llm/rate_limit.py`: parses non-negative delta-seconds (int/float) and RFC 9110 HTTP-date (`email.utils.parsedate_to_datetime`), clamping past dates to `0.0` and returning `None` on malformed/blank values.
  - Updated `LLMRouter.complete_structured` pass-1/pass-2 scheduling:
    - Pass-1 `429` ALWAYS fails over immediately to the next target (0 sleep).
    - Pass-2 skips any target that returned `429` without `Retry-After`, OR whose `Retry-After` exceeds remaining `call_deadline_s` (measured relative to when the `429` occurred, i.e., `retry_at = 429_clock + retry_after_s`, sleeping `max(0.0, retry_at - now)` only if `retry_at < deadline`!).
    - Pass-2 continues fast retry for `5xx`/timeout/connection failures.

- [ ] **Step 1: Write failing tests for `parse_retry_after`, `OpenAICompatTransport` `Retry-After` header extraction, and real-stub `LLMRouter` failover/pass-2 timing**
  - Create `backend/tests/test_llm_rate_limit.py`:
    - `test_parse_retry_after_seconds_http_date_past_and_malformed`
    - `test_openai_transport_parses_429_retry_after_seconds_and_http_date`
    - `test_router_429_failover_under_2s_and_never_sleeps_before_trying_next_target`: Target 1 returns `429` with `Retry-After: 0.5`, Target 2 returns `200`; verifies elapsed `< 0.5s` (0 sleep before Target 2) and Target 1 hit once.
    - `test_router_skips_target_in_pass2_when_retry_after_exceeds_deadline_or_missing`: (a) `Retry-After: 120` with `call_deadline_s=30` -> zero second request to Target 1, zero sleep; (b) `429` with no `Retry-After` -> zero second request in pass 2; (c) `503` -> retried in pass 2.
    - `test_router_waits_for_short_retry_after_in_pass2_only_after_chain_exhausted`: Target 1 `429 Retry-After: 0.05` -> Target 2 `503` -> pass 2 waits remaining `<= 0.05s` and succeeds on Target 1 (verified with fake clock/sleep!).

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_llm_rate_limit.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `parse_retry_after` and refine `LLMRouter` pass-2 `retry_at` tracking**

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_llm_rate_limit.py backend/tests/test_llm_router.py -v -rs && uv run mypy --strict backend`
  Expected: PASS (`0 skipped`).

- [ ] **Step 5: Commit**
  `git commit -m "feat(llm): add Retry-After parser and deadline-aware pass-2 429 discipline"`

---

### Task 3: In-Memory Per-API-Key RPM Token Bucket Limiter (`A3`)

**Files:**
- Modify: `backend/faren/llm/models.py` (add `"rate_limited_local"` to internal `AttemptStatus` — NOT in OpenAPI! `b2`)
- Modify: `backend/faren/llm/rate_limit.py`
- Modify: `backend/faren/llm/router.py`
- Modify: `backend/tests/test_llm_rate_limit.py`

**Interfaces:**
- Consumes: `LLMRouter` (`faren.llm.router`).
- Produces:
  - `api_key_fingerprint(api_key: str) -> str` (SHA-256 prefix `"key:<12-hex>"`, never exposing raw key).
  - `LocalRpmLimitError(LLMRouterError)` carrying `wait_s: float` in `backend/faren/llm/rate_limit.py` (`b2` — distinct from upstream `TransportRateLimitError`!).
  - `KeyedRpmLimiter(requests_per_minute: float, *, burst: int | None = None, clock: Callable[[], float] | None = None, sleep_fn: Callable[[float], Awaitable[None]] | None = None)`:
    - `async def acquire(self, key_fingerprint: str, *, deadline: float | None = None) -> float` (returns seconds waited; if required wait exceeds `deadline - clock()`, raises `LocalRpmLimitError(wait_s)` immediately without oversleeping).
  - Optional `rpm_limiter: KeyedRpmLimiter | None = None` parameter on `LLMRouter.__init__`. On `LocalRpmLimitError`, `LLMRouter` records `AttemptRecord(status="rate_limited_local")`, does **NOT** increment/trip the target's `CircuitBreaker` (`b2`!), makes zero network call, and fails over to the next target (which may hold a different API key).

- [ ] **Step 1: Write failing tests with injectable fake clock proving <= N requests/minute leave to network and local RPM does not trip circuit breaker**
  - Add to `backend/tests/test_llm_rate_limit.py`:
    - `test_keyed_rpm_limiter_enforces_rate_per_api_key_with_fake_clock`: configured at `12 RPM` (`burst=2`), issues 5 calls -> first 2 immediate (`0s`), calls 3–5 sleep `5.0s` each; a second distinct API key has its own independent bucket; raw API key never stored in limiter dict keys!
    - `test_router_with_rpm_limiter_respects_call_deadline_and_never_trips_circuit_breaker`: when next RPM token requires `10s` wait but `call_deadline_s=2.0`, router aborts fast without sleeping `10s`, makes zero network call, logs `status="rate_limited_local"`, and leaves `router.circuit_breaker.is_open(target.name) is False` (`b2`)!

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_llm_rate_limit.py -k rpm -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `KeyedRpmLimiter` and integrate optional `rpm_limiter` into `LLMRouter`**
  Invoke `rpm_limiter.acquire` BEFORE budget reservation so deadline-rejected rate-limited attempts never reserve tokens or hit the network.

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_llm_rate_limit.py backend/tests/test_llm_router.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(llm): add in-memory per-API-key RPM token bucket with injectable clock"`

---

### Task 4: Migration `0003_llm_budget.sql` & `SqliteTokenBudgetStore` (`A3`, `A9`, `R7a–c`, Fable Note #3)

**Files:**
- Create: `backend/faren/storage/migrations/0003_llm_budget.sql`
- Create: `backend/faren/llm/budget_store.py`
- Modify: `backend/faren/llm/guards.py`
- Modify: `backend/faren/llm/router.py`
- Modify: `backend/tests/test_storage_db.py` (`b8`: update latest `schema_version` assertion from `0002_core_tables.sql` to `0003_llm_budget.sql`)
- Modify: `backend/tests/test_api_security.py` (`b8`: update `/api/health` `schema_version` assertion to `0003_llm_budget.sql`)
- Test: `backend/tests/test_llm_budget_store.py`

**Interfaces:**
- Consumes: `Database` (`faren.storage.db`), `format_sqlite_utc` (`faren.time`), `BudgetExceededError` (`faren.llm.models`), `TokenBudgetTracker` (`faren.llm.guards`).
- Produces:
  - `0003_llm_budget.sql` creating:
    - `llm_budget_ledger`: `reservation_id TEXT NOT NULL`, `scope TEXT NOT NULL CHECK (scope IN ('source', 'global'))`, `budget_key TEXT NOT NULL`, `reserved_tokens INTEGER NOT NULL CHECK (reserved_tokens >= 0)`, `settled_tokens INTEGER NOT NULL DEFAULT 0 CHECK (settled_tokens >= 0)`, `state TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'expired', 'released'))`, `day_utc TEXT NOT NULL`, `created_at TEXT NOT NULL`, `settled_at TEXT`, `PRIMARY KEY (reservation_id, scope)` + index `(day_utc, scope, budget_key, state)`.
    - `model_configs` (`b3` — NO rigid SQLite `CHECK` on evolving `role`/`provider`/`response_format_mode` enums; validated by Pydantic!): `role TEXT NOT NULL`, `priority INTEGER NOT NULL CHECK (priority >= 0)`, `target_name TEXT NOT NULL`, `provider TEXT NOT NULL`, `model TEXT NOT NULL`, `base_url TEXT`, `extra_body_json TEXT NOT NULL DEFAULT '{}'`, `supports_structured_output INTEGER NOT NULL DEFAULT 1 CHECK (supports_structured_output IN (0, 1))`, `response_format_mode TEXT NOT NULL DEFAULT 'json_object'`, `timeout_s REAL NOT NULL DEFAULT 30.0 CHECK (timeout_s > 0)`, `max_tokens INTEGER NOT NULL DEFAULT 4096 CHECK (max_tokens >= 64)`, `enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))`, `updated_at TEXT NOT NULL`, `PRIMARY KEY (role, target_name)`.
  - Single unified async **`TokenBudgetStore` Protocol (`B-R2`)** in `backend/faren/llm/budget_store.py`:
    - `async def reserve(self, budget_key: str, estimated_tokens: int, *, source_daily_limit: int | None, global_daily_limit: int | None) -> str`
    - `async def settle(self, reservation_id: str, actual_tokens: int) -> int`
    - `async def release(self, reservation_id: str) -> int`
    - `async def daily_total(self, scope: Literal["source", "global"], budget_key: str, *, day_utc: str | None = None) -> int`
  - Two implementations of `TokenBudgetStore`:
    1. `InMemoryTokenBudgetStore` (wraps `TokenBudgetTracker` seamlessly so existing M0 tests passing `budget_tracker=...` still work while `LLMRouter` internally holds ONE single `self._budget_store: TokenBudgetStore` — rejecting passing both `budget_tracker` and `budget_store` with `ValueError`!).
    2. `SqliteTokenBudgetStore(db, *, today_utc_fn=..., now_utc_fn=...)`:
       - `reserve(...)`: single `db.run(...)` atomic check + insert for `scope="source"` and/or `scope="global"`; counts `SUM(CASE WHEN state='reserved' THEN reserved_tokens WHEN state IN ('settled', 'expired') THEN settled_tokens ELSE 0 END)` (**including `reserved + settled + expired`, EXCLUDING `released`** per Fable Note #3!). Raises `BudgetExceededError` with zero rows written if either cap would be exceeded.
       - `settle(reservation_id, actual_tokens)`: updates rows by `reservation_id` (preserving the reservation's original `day_utc` even if UTC midnight crossed mid-call — `B-R2`!), setting `state='settled'`, `settled_tokens = max(0, actual_tokens)`, `settled_at = ...` (idempotent).
       - `release(reservation_id)`: updates `reserved -> released` (`settled_tokens = 0`) strictly for pre-network failures.
       - `expire_stale_reservations(*, now: datetime | None = None, prune_older_than_days: int = 30) -> tuple[int, int]`: startup crash sweep transitioning all `state='reserved'` rows to `state='expired'` with `settled_tokens = reserved_tokens` (`R7a`), plus pruning terminal rows (`settled`/`expired`/`released`) older than `prune_older_than_days` UTC days (`b4`).
  - `LLMRouter` guarantees every reservation enters a terminal state inside `try`/`finally` (`B-R2`): if `transport.invoke` was invoked and exited via timeout, transport error, OR `asyncio.CancelledError` without returning provider `usage`, `finally:` settles conservatively to `estimated_prompt_tokens` (using `asyncio.shield` so `CancelledError` never strands a `reserved` row!); if cancelled before network invoke, `finally:` calls `release(reservation_id)`.

- [ ] **Step 1: Write failing tests for migration `0003`, 20-way concurrent race, crash `expired` sweep, `released` exclusion, UTC midnight settlement, cancellation settlement, and pruning**
  - Create `backend/tests/test_llm_budget_store.py`:
    - `test_migration_0003_is_idempotent_and_preserves_existing_0002_rows`
    - `test_sqlite_budget_store_20_concurrent_reservations_never_exceed_source_or_global_cap`: launches `asyncio.gather` of 20 coroutines reserving `1000` tokens against `limit=5500` -> exactly 5 succeed, 15 raise `BudgetExceededError`, DB total `== 5000 <= 5500`.
    - `test_sqlite_budget_store_daily_total_counts_reserved_settled_expired_and_excludes_released` (explicitly pins Fable Note #3!).
    - `test_sqlite_budget_store_startup_crash_sweep_marks_reserved_as_expired_and_prunes_old_rows`: inserts `reserved` rows + 31-day-old `settled` row, reopens DB on same tmp file, calls `expire_stale_reservations(prune_older_than_days=30)`, verifies stale `reserved` became `expired` counting against cap and 31-day-old row was pruned!
    - `test_sqlite_budget_store_utc_midnight_charges_reservation_day_and_new_day_starts_at_zero`: reserves at `23:59:59Z`, advances clock to `00:00:01Z`, settles -> tokens attributed strictly to `day_1`, `day_2` starts at `0` (`B-R2`)!
    - `test_router_settles_cancelled_and_usage_less_in_flight_calls_to_estimated_prompt_tokens`: (a) stub times out -> settled to `estimated_prompt_tokens`; (b) caller cancels `complete_structured` task mid-flight inside `transport.invoke` -> `CancelledError` propagates AND ledger row is `settled` with `settled_tokens == estimated_prompt_tokens` (NOT stuck `reserved` — `B-R2`!).
    - `test_router_rejects_passing_both_budget_tracker_and_budget_store`: raises `ValueError` (`B-R2`).

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_llm_budget_store.py -v`
  Expected: FAIL.

- [ ] **Step 3: Create `0003_llm_budget.sql`, implement `TokenBudgetStore` + `InMemoryTokenBudgetStore` + `SqliteTokenBudgetStore`, wire into `LLMRouter`, and update `schema_version` assertions in `test_storage_db.py` & `test_api_security.py` (`b8`)**

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_llm_budget_store.py backend/tests/test_storage_db.py backend/tests/test_api_security.py backend/tests/test_llm_router.py -v -rs && uv run mypy --strict backend`
  Expected: PASS (`0 skipped`).

- [ ] **Step 5: Commit**
  `git commit -m "feat(llm): add 0003_llm_budget migration and atomic SqliteTokenBudgetStore with crash expiry"`

---

### Task 5: `ModelConfigRepository`, Default `:free` Chains (`extra_body.reasoning`) & Paid-Model Safety Guard (`A3`, `R7d`, ADR-002 Amendment 1)

**Files:**
- Create: `backend/faren/llm/model_config.py`
- Modify: `backend/faren/llm/router.py`
- Test: `backend/tests/test_llm_model_config_and_redaction.py`

**Interfaces:**
- Consumes: `ModelTarget`, `RouterConfig`, `RoleName` (`faren.llm.models`); `Database` (`faren.storage.db`).
- Produces:
  - `FAREN_ALLOW_PAID_MODELS_ENV = "FAREN_ALLOW_PAID_MODELS"`, `OPENROUTER_API_KEY_ENV = "OPENROUTER_API_KEY"`, `DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"`, `DEFAULT_SECRETS_ENV_PATH = Path("~/.config/faren/.env")`.
  - `PaidModelNotAllowedError(LLMRouterError)`
  - `is_loopback_base_url(base_url: str | None) -> bool` (True iff `urlsplit(base_url).hostname` is in `{"127.0.0.1", "localhost", "::1"}`).
  - `is_openrouter_host(base_url: str | None) -> bool` (True iff `base_url is None` or `urlsplit(base_url).hostname == "openrouter.ai"`).
  - `assert_target_billing_allowed(target: ModelTarget, *, env: Mapping[str, str] | None = None) -> None` (`B-R1`):
    - Always allows `provider == "fake"`.
    - Always allows when `env.get("FAREN_ALLOW_PAID_MODELS") == "1"`.
    - Allows `provider == "openai_compat"` iff `is_loopback_base_url(target.base_url)` (remote `openai_compat` ALWAYS rejected without `FAREN_ALLOW_PAID_MODELS=1`, even if slug ends with `:free` — `B-R1a`!).
    - Allows `provider == "openrouter"` iff `is_openrouter_host(target.base_url)` AND `target.model.endswith(":free")` AND `"route" not in target.extra_body` AND (if `"models"` in `target.extra_body`, it is a non-empty list of strings where EVERY element ends with `:free` — `B-R1b`!).
    - Otherwise raises `PaidModelNotAllowedError`.
  - `default_free_router_config(*, api_key: str, base_url: str = DEFAULT_OPENROUTER_BASE_URL) -> RouterConfig`: configures all 4 roles (`explorer`, `repairer`, `analyst`, `canary`) using verified `:free` OpenRouter slugs (`meta/muse-ember-1.1:free` with `extra_body={"reasoning": {"effort": "low"}}`, `nvidia/nemotron-3.5-super-vl:free` with `extra_body={"reasoning": {"enabled": False}}`, etc. — with distinct primary targets for `explorer` vs `canary`!).
  - `ModelConfigRepository` (synchronous static methods operating on `sqlite3.Connection`, matching `storage/repositories.py`): `upsert_targets`, `list_chains(conn, *, api_key_resolver=..., env=...) -> RouterConfig` (enforcing `assert_target_billing_allowed` on load!).
  - `load_openrouter_api_key(*, env: Mapping[str, str] | None = None, secrets_path: Path = DEFAULT_SECRETS_ENV_PATH) -> str | None` (reads `OPENROUTER_API_KEY` from process env or `.env` file safely without printing/logging or mutating `os.environ`).
  - `LLMRouter.__init__` AND `LLMRouter.complete_structured` BOTH call `assert_target_billing_allowed(target)` BEFORE touching transport/budget/RPM (`R7d`)!

- [ ] **Step 1: Write failing tests for `:free` guard at load & invoke time, `B-R1` bypasses, loopback exemption, `FAREN_ALLOW_PAID_MODELS=1`, `model_configs` round-trip, and `.env` loader**
  - Create `backend/tests/test_llm_model_config_and_redaction.py`:
    - `test_paid_model_guard_rejects_remote_non_free_and_bypasses_at_load_and_invoke_time` (`B-R1`): verifies rejection (0 network calls!) on (a) `openrouter` `"openai/gpt-4o"`, (b) remote `openai_compat` `"https://api.example.com/v1"` with `"foo:free"` (`B-R1a`), (c) `openrouter` with `model="meta/muse-ember-1.1:free"` + `extra_body={"models": ["meta/muse-ember-1.1:free", "openai/gpt-4o"]}` (`B-R1b`), (d) `openrouter` with `extra_body={"route": "fallback"}`, (e) `openrouter` pointing at non-`openrouter.ai` `base_url`, and (f) post-init mutation before `complete_structured`!
    - `test_paid_model_guard_allows_loopback_openai_compat_and_fake_and_explicit_env_override`: loopback `http://127.0.0.1:11434/v1` with `model="llama3.2"` passes without `FAREN_ALLOW_PAID_MODELS`; `openrouter` with `base_url="http://127.0.0.1:..."` is rejected without `:free` + `openrouter.ai`; setting `FAREN_ALLOW_PAID_MODELS="1"` unlocks remote non-`:free`.
    - `test_default_free_router_config_sets_reasoning_extra_body_and_distinct_canary_primary`
    - `test_model_config_repository_round_trip_and_disabled_filtering`
    - `test_load_openrouter_api_key_reads_tmp_env_file_without_logging`

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_llm_model_config_and_redaction.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `model_config.py` and invoke-time guard in `LLMRouter`**
  Note: keep existing M0 `test_llm_router.py` passing (`FakeLLM` targets use `provider="fake"` or check if any M0 test creates `provider="openrouter"` with non-`:free` slug — inspect `test_llm_router.py` first and update any non-`:free` mock slugs in M0 tests to `...:free` or `provider="fake"` cleanly!).

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_llm_model_config_and_redaction.py backend/tests/test_llm_router.py -v -rs && uv run mypy --strict backend`
  Expected: PASS (`0 skipped`).

- [ ] **Step 5: Commit**
  `git commit -m "feat(llm): add ModelConfigRepository, default :free chains, and load+invoke paid-model guard"`

---

### Task 6: Comprehensive API-Key Redaction Audit Across Logs, Telemetry, Exceptions & SSE (`A3`, Opus #15)

**Files:**
- Modify: `backend/faren/llm/redaction.py`
- Modify: `backend/faren/llm/router.py`
- Modify: `backend/tests/test_llm_model_config_and_redaction.py`

**Interfaces:**
- Consumes: `LLMRouter`, `OpenAICompatTransport`, `FaultInjectionLLMStub`, `redact_secrets`, `SecretRedactionFilter`.
- Produces:
  - `LLMRouter` scrubs all configured target `api_key` values (and Bearer/OpenRouter `sk-or-v1-...` token patterns) from `AttemptRecord.error_message` and raised `LLMChainExhaustedError` / `LLMTruncationError` / `LLMRouterError` strings before appending to `self._telemetry` or raising.
  - `SecretRedactionFilter` attaches to **handlers** (and `install_log_record_redaction` wraps `logging.setLogRecordFactory` — `b1`) so child loggers (`openai._base_client`, `httpx._client`, `faren.llm.openai_transport`) propagating to parent handlers are guaranteed to be scrubbed (both `record.msg`, `record.args`, and formatted `exc_text`)!

- [ ] **Step 1: Write failing end-to-end redaction test (Opus criterion #15, `b1`)**
  - Add to `backend/tests/test_llm_model_config_and_redaction.py`:
    - `test_synthetic_api_key_never_leaks_across_logs_child_loggers_telemetry_exceptions_and_sse`: uses synthetic key `sk-or-v1-SYNTHETIC-CANARY-998877665544` against `FaultInjectionLLMStub`: (1) emits a log record explicitly from child logger `logging.getLogger("openai._base_client")` containing the synthetic key (`b1`), (2) failing `401` response whose JSON body maliciously echoes back the `Authorization` header value, followed by (3) failing `500` echoing the key, followed by (4) successful `200` on fallback target. Asserts the synthetic key string NEVER appears in: captured handler/caplog formatted output across `faren`, `openai._base_client`, `httpx._client`, `router.telemetry` serialized JSON, raised `LLMChainExhaustedError` message (on solo failing chain), or serialized SSE event payloads.

- [ ] **Step 2: Run test to verify failure**
  Run: `uv run pytest backend/tests/test_llm_model_config_and_redaction.py -k synthetic_api_key -v`
  Expected: FAIL (echoed key leaks into `AttemptRecord.error_message` / exception / logs).

- [ ] **Step 3: Complete redaction wiring in `redaction.py`, `openai_transport.py`, and `router.py`**

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_llm_model_config_and_redaction.py backend/tests/test_llm_openai_transport.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(llm): enforce API key redaction across transport errors, router telemetry, and logs"`

---

### Task 7: L2 Cassette Recorder/Replayer Infrastructure (`A8`, `n5`, Opus #16)

**Files:**
- Create: `backend/faren/llm/cassette.py`
- Modify: `backend/faren/llm/__init__.py`
- Test: `backend/tests/test_llm_cassettes_l2.py`

**Interfaces:**
- Consumes: `LLMTransport`, `RawLLMOutcome`, `ModelTarget`, `redact_secrets`.
- Produces:
  - `CassetteMissError(LLMRouterError)`
  - `CassetteHeader(BaseModel)`: `schema_version: Literal[1] = 1`, `recorded_at: UtcDatetime`, `model: str`, `provider: ProviderKind`, `command: str`.
  - `CassetteEntry(BaseModel)`: `request_fingerprint: str` (SHA-256 of normalized request payload: `model`, `messages`, `max_tokens`, `temperature`, `response_format`, `extra_body` — ZERO API keys, ZERO `Authorization`, ZERO volatile timestamps), `normalized_request: dict[str, Any]`, `response: RawLLMOutcome` (or serialized transport error metadata).
  - `CassetteFile(BaseModel)`: `header: CassetteHeader`, `entries: list[CassetteEntry]`.
  - `CassetteTransport` implementing `LLMTransport`:
    - `mode: Literal["replay", "record"]` (default `"replay"`).
    - In `"replay"` mode: computes `request_fingerprint`, returns exact recorded `RawLLMOutcome` (or re-raises recorded `TransportError`). On ANY miss, raises **`CassetteMissError` immediately — NEVER touches `inner_transport` or network (`n5`)**!
    - In `"record"` mode: delegates to `inner_transport`, scrubs secrets from recorded payloads, writes atomically to `cassette_path` with `recorded_at`, `model`, and `command` header, and asserts `"Authorization"` and raw `api_key` do not appear anywhere in the serialized JSON!

- [ ] **Step 1: Write failing tests for cassette recording, deterministic offline replay, hard miss error, and secret scrubbing**
  - Create `backend/tests/test_llm_cassettes_l2.py`:
    - `test_cassette_record_and_offline_replay_round_trip`: records against local `FaultInjectionLLMStub` with synthetic key, verifies cassette JSON has `recorded_at`/`model`/`command`, ZERO `"Authorization"`, ZERO synthetic key; then replays with `inner_transport=None` -> exact match.
    - `test_cassette_replay_miss_raises_hard_error_and_never_calls_network`: alters prompt message -> raises `CassetteMissError`, inner spy transport called `0` times.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_llm_cassettes_l2.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/llm/cassette.py` and export public M2b symbols in `backend/faren/llm/__init__.py`**

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_llm_cassettes_l2.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(llm): add L2 CassetteTransport with normalized fingerprints and hard miss errors"`

---

### Task 8: Record Real OpenRouter `:free` L2 Cassettes (`@pytest.mark.llm_live`) & Offline CI Replay Suite (`A8`, `B2`, Opus #16)

**Files:**
- Create: `backend/tests/l2_cassettes/structured_simple_json.json` (recorded live via `@pytest.mark.llm_live` — NEVER hand-edited!)
- Create: `backend/tests/l2_cassettes/structured_fenced_json.json` (recorded live via `@pytest.mark.llm_live` — NEVER hand-edited!)
- Modify: `backend/tests/test_llm_cassettes_l2.py`

**Interfaces:**
- Consumes: `LLMRouter`, `OpenAICompatTransport`, `CassetteTransport`, `SqliteTokenBudgetStore`, `default_free_router_config`, `load_openrouter_api_key` (Tasks 1–7).
- Produces:
  - `@pytest.mark.llm_live` recording tests (run manually/explicitly, excluded from default CI `-m "not docker and not llm_live"`): if `FAREN_RECORD_L2_CASSETTES != "1"`, fail explicitly with a clear message instead of skipping (`b6` — zero-skip consistency); enforce `FAREN_ALLOW_PAID_MODELS` unset (`:free` only!) + global daily token cap `<= 200_000`; verify default `:free` slugs against live OpenRouter and if any slug was removed upstream, update `default_free_router_config` cleanly rather than hand-editing cassettes (`b6`); record real OpenRouter `:free` structured JSON (`response_format={"type": "json_object"}`) and fenced-JSON (`supports_structured_output=False`) responses into `backend/tests/l2_cassettes/*.json`.
  - Default L2 offline replay tests (run in CI with `0 skipped` and zero network!): replay every cassette under `backend/tests/l2_cassettes/*.json` through `LLMRouter.complete_structured`, validating Pydantic schema parsing, `used_fenced_fallback` behavior, token accounting, header integrity (`recorded_at`, `model`, `command`), and scanning every cassette file for absence of `"Authorization"` and `"sk-or-"` key prefixes!

- [ ] **Step 1: Add the `@pytest.mark.llm_live` recorder tests and offline L2 replay + header/secret audit tests to `backend/tests/test_llm_cassettes_l2.py`**

- [ ] **Step 2: Record real `:free` cassettes using `~/.config/faren/.env` (under `:free` guard + 200k token cap)**
  Run: `FAREN_RECORD_L2_CASSETTES=1 uv run pytest -m llm_live backend/tests/test_llm_cassettes_l2.py -v -rs`
  Expected: Both real `:free` cassettes recorded cleanly with `0` paid models used and `< 15k` tokens spent; zero API keys anywhere in output or cassette files.

- [ ] **Step 3: Verify offline replay in default test suite (zero network)**
  Run: `uv run pytest backend/tests/test_llm_cassettes_l2.py -m "not llm_live" -v -rs`
  Expected: ALL PASS (`0 skipped`).

- [ ] **Step 4: Commit**
  `git commit -m "test(llm): record real OpenRouter :free L2 cassettes and enable offline CI replay"`

---

### Task 9: Wire Startup Stale-Reservation Expiry in FastAPI Lifespan & Full M2b Verification Gate

**Files:**
- Modify: `backend/faren/api/app.py` (ONLY if executing after M2a merge: call `SqliteTokenBudgetStore(db).expire_stale_reservations()` on startup lifespan right beside `RunRepository.sweep_stale_running`, storing `app.state.llm_budget_store`; ZERO route/DTO/OpenAPI changes!)
- Modify: `backend/tests/test_llm_budget_store.py`

**Interfaces:**
- Consumes: `SqliteTokenBudgetStore.expire_stale_reservations` (Task 4), `create_app` (`faren.api.app`).
- Produces: Crash-recovered `llm_budget_ledger` on every FastAPI startup verified by an L1 lifespan test.

- [ ] **Step 1: Write failing lifespan crash-recovery test**
  - Add `test_app_startup_expires_stale_llm_budget_reservations` in `backend/tests/test_llm_budget_store.py`: inserts a `reserved` ledger row, starts `create_app(db_path=tmp_db)` via lifespan, verifies row transitioned to `state='expired'` with `settled_tokens == reserved_tokens` and counts toward daily cap.

- [ ] **Step 2: Run test to verify failure**
  Run: `uv run pytest backend/tests/test_llm_budget_store.py -k app_startup_expires -v`
  Expected: FAIL.

- [ ] **Step 3: Wire `SqliteTokenBudgetStore(db).expire_stale_reservations()` into `create_app` lifespan**

- [ ] **Step 4: Run full verification suite (including zero OpenAPI diff)**
  Run:
  ```bash
  uv sync --frozen --dev
  uv run ruff check .
  uv run ruff format --check .
  uv run mypy --strict backend
  uv run pytest -m fixture -v -rs
  uv run pytest -m "not docker and not llm_live" -rs
  uv run pytest -m docker -v -rs
  uv run python -m faren.api.export_openapi /tmp/m2b_openapi.json && diff -u frontend/openapi.json /tmp/m2b_openapi.json
  ```
  Expected: ALL PASS with **0 skipped** and **0 OpenAPI diff**.

- [ ] **Step 5: Commit**
  `git commit -m "feat(api): expire stale llm_budget_ledger reservations on startup lifespan"`
