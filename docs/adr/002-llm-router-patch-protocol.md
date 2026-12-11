# ADR-002: `SourceSpec` Atomic Patch Protocol and Zero-LangChain `LLMRouter`

- **Status:** Accepted (Spike 2 **PASS** — Fable 5.2 **APPROVE** with mandatory refinements R1–R6 & M4 notes integrated)
- **Date:** 2026-12-09
- **Spike Branch:** `spike/02-llm-patch-router` (throwaway worktree `../faren-spike-2`)
- **Architecture Spec:** `docs/spec/architecture.md` (§3.1, §3.8, §6 Spike 2)
- **Evidence Artifacts:** `spike/schema.py`, `spike/router.py`, `spike/stub_server.py`, `spike/fixtures.py`, `tests/test_spike2.py`, `spike/results/live_benchmark_results.json`

---

## 1. Context

Faren's Repairer Agent must evolve immutable `SourceSpec` versions (`vN -> vN+1`) when a monitored website changes its DOM structure, without risking partial state corruption, syntax errors, free-tier API quota storms, or LangChain dependency bloat.

`docs/spec/architecture.md` (§3.1, §3.8, §6) sets strict pre-M0 Spike 2 exit gates:
1. **Atomic `SourceSpec` Patch Schema (Pydantic v2):** Support structured code edits (`replace_extractor_code` vs `patch_extractor_blocks` — strictly **no unified diffs**), plus `add_learning` and `retire_learning`. Every patch must be validated with `ast.parse` and a dry run against a `SnapshotBundle` before committing `vN+1`; truncated or invalid responses must never partially apply.
2. **Thin Zero-LangChain `LLMRouter`:** Built directly on official async SDKs (`openai.AsyncOpenAI` with `max_retries=0`, plus Anthropic normalization) and verified against a real local HTTP fault-injection stub server for:
   - `429` failover in `<= 2s`
   - `500` / `503` and read-timeout failover
   - Explicit truncation detection (`finish_reason="length"` / `stop_reason="max_tokens"`) on both standard and streaming responses
   - Bounded attempts `<= chain_len * 2` with typed exhaustion error
   - Pre-call per-source daily token budget guard rejecting over-budget calls before touching the network
   - Per-target circuit breaker skipping unhealthy providers during cooldown
   - Capability flag enabling fenced-JSON (` ```json ... ``` `) + Pydantic fallback for models lacking native structured output / tool calling
   - Complete token usage accounting across **all** attempts, including failed and truncated calls
3. **Live OpenRouter Comparison:** 2 responsive OpenRouter `:free` models × 20 realistic repair trials at `max_tokens=4096` comparing full-file replacement vs search/replace blocks against:
   - First-try schema-valid + clean `ast.parse` apply rate `>= 90%`
   - With 1 self-correction retry rate `>= 95%`
   - Zero truncations (`0`) at `4096` output tokens
   - Honest reporting of actual functional repair rate on mutated `v3` HTML snapshots

---

## 2. Decision Summary

### 2.1 Locked Patch Format: `patch_extractor_blocks` (Primary) + `replace_extractor_code` (Controlled Fallback)
1. **Default Repairer protocol:** **`patch_extractor_blocks`** (ordered exact unique `{search, replace}` pairs). In our 40-trial live OpenRouter benchmark across 10 distinct Turkish scholarship `v3` DOM drift scenarios, `patch_extractor_blocks` passed every mandatory gate on **both models individually and combined**:
   - **19/20 (95.0%)** first-try valid apply (`10/10` on `meta/muse-ember-1.1:free`, `9/10` on `nvidia/nemotron-3.5-super-vl:free`) — exceeds `>= 90%`
   - **20/20 (100.0%)** with 1 self-correction retry — exceeds `>= 95%`
   - **0/20** truncations at `4096` output tokens — meets `0`
   - **0/20** search-block lookup or ambiguity failures
   - **30.8% fewer completion tokens** (`1,159.3` vs `1,675.7` mean), **25.0% fewer total tokens** (`73,031` vs `97,310`), and **21.8% lower median latency** (`9.89s` vs `12.64s`) than full-file replacement, while preserving tested helper functions untouched.
2. **Retained fallback operation:** **`replace_extractor_code`** remains in the `SourceSpecPatch` discriminated union strictly for:
   - Initial `SourceSpec v1` authoring during **Explore** (no existing code to patch),
   - Full paradigm shifts (e.g., migrating HTML/BeautifulSoup to JSON/XHR or sandboxed PDF `pdfplumber`), and
   - Repairer Attempt 2 escalation if a `patch_extractor_blocks` call fails with `PatchOperationError` (snippet not found or ambiguous).
3. **Unified diffs are permanently prohibited:** Models must never emit `@@ ... @@` hunks or line-numbered diffs.

### 2.2 Canonical `SourceSpecPatch` Schema (Pydantic v2)

All models enforce `ConfigDict(extra="forbid")` so misplaced fields fail immediately at schema validation rather than silently dropping data:

```python
class SearchReplaceBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    search: str = Field(..., min_length=1)   # Must match verbatim and uniquely (count == 1)
    replace: str                              # Must differ from search

class ReplaceExtractorCodeOp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["replace_extractor_code"] = "replace_extractor_code"
    code: str = Field(..., min_length=1)

class PatchExtractorBlocksOp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["patch_extractor_blocks"] = "patch_extractor_blocks"
    blocks: list[SearchReplaceBlock] = Field(..., min_length=1)

class AddLearningOp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["add_learning"] = "add_learning"
    id: str = Field(..., min_length=1)
    note: str = Field(..., min_length=1, max_length=400)
    category: Literal["dom", "fetch", "parsing", "quirk"] = "dom"

class RetireLearningOp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["retire_learning"] = "retire_learning"
    learning_id: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1, max_length=300)

# Reserved for M4 per architecture.md §3.1 (requires user HITL approval if domain changes):
# UpdateFetchPlanOp(op="update_fetch_plan", fetch_plan=FetchPlan)

PatchOperation = Annotated[
    ReplaceExtractorCodeOp | PatchExtractorBlocksOp | AddLearningOp | RetireLearningOp,
    Field(discriminator="op"),
]

class SourceSpecPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(..., min_length=1, max_length=500)  # Widened from 300 -> 500 per Spike 2 finding
    operations: list[PatchOperation] = Field(..., min_length=1)
    # Model validator: at most one code-modifying op (replace_extractor_code XOR patch_extractor_blocks)
```

### 2.3 Atomic Pre-Commit Validation Pipeline (`apply_patch_atomic`)

Every patch application executes strictly copy-on-write and commits immutable `SourceSpec(version=vN+1)` **only** after all four gates pass:
1. **Isolated Operation Apply:** Deep-copy `extractor_code` and `learnings`. Apply blocks sequentially requiring `occurrences == 1` (`PatchOperationError` on `0` or `>1` matches); reject duplicate `add_learning.id`, unknown `retire_learning.learning_id`, and active learning count exceeding `20`.
2. **AST & Entrypoint Gate (`validate_extractor_ast`):** Run `ast.parse(candidate_code)` and verify a top-level `def extract(bundle):` accepting at least 1 positional argument (`PatchSyntaxError` on failure).
3. **Sandboxed Dry-Run & Schema Gate (R1, R3, R6):** Execute `extract(bundle)` strictly via the async `SandboxRunner` (`DockerSandboxRunner` per ADR-001 in M2/M4 — **never `exec()` LLM-authored Python in the host process**; Spike 2's in-memory dry run is a throwaway harness and MUST NOT be ported to production). Verify `list[dict]` return type, strict `RecordSchema` types/required fields, absolute `http://`/`https://` URLs only (relative `/` paths rejected because host notification templates render links directly from `record.url`), `record_key: list[str]` (non-empty list of required schema field names — no expression language), **zero duplicate normalized keys within the same run**, no undeclared fields, and (when `enforce_min_records=True`) `len(records) >= expectations.min_records` and `fill_rate >= expectations.min_fill_rate` (`PatchDryRunError` on failure).
4. **Immutable Commit:** Construct and return `vN+1` via `spec.model_copy(deep=True, update=...)`. Any failure in steps 1–3 leaves `vN` completely untouched — zero partial application (including zero leaked `add_learning`/`retire_learning` mutations).

### 2.4 Locked `LLMRouter` Contract (Zero LangChain)

1. **SDK Ownership & Transport (R4):**
   - Uses official `openai.AsyncOpenAI(..., max_retries=0, timeout=float(target.timeout_s))` directly for OpenAI-compatible and OpenRouter providers (no LangChain, no hidden SDK retries).
   - **v1 Provider Scope (R4):** Native Anthropic SDK integration was NOT live-tested in Spike 2 (only the `stop_reason` field was stub-verified); v1 therefore standardizes strictly on OpenAI-compatible / OpenRouter endpoints while retaining `stop_reason="max_tokens"` normalization for gateway compatibility.
   - **Agent Loop Scope (R4):** Spike 2 proved `complete_structured` only (not native tool-calling loops on `:free` models). Explorer, Repairer, and Analyst host loops therefore use **structured JSON action envelopes over `complete_structured`** (same proven, fenced-JSON-compatible path) unless native tool calling is separately validated in M2.
   - **Important SDK compatibility finding (`openai==3.66.0`):** `openai>=3` migrated internally from `httpx` to `httpx2` and raises `TypeError` if passed an `httpx.Timeout` instance. Always pass a plain `float` (or 4-tuple) timeout and catch `openai.APITimeoutError`, `httpx.TimeoutException`, `httpx2.TimeoutException`, and `asyncio.TimeoutError`.
2. **Role-Based Failover Chains, Call Deadline & Error Taxonomy (R2, R5):**
   - Configured per role (`explorer`, `repairer`, `analyst`, `canary`) as ordered `list[ModelTarget]`.
   - **Per-call total wall-clock deadline (`call_deadline_s`, R2):** Every `complete_structured` call enforces an overall deadline (bounding worst-case `chain_len * 2 * timeout_s`) and clamps per-attempt timeouts to remaining deadline; expiry fails fast with `LLMChainExhaustedError`.
   - **Gateway `provider_error` detection (R2):** HTTP `200` responses containing a top-level `error` object or empty `choices` (`not resp.choices`) MUST NOT raise an unhandled `IndexError`; treat as `status="provider_error"`, record a circuit-breaker failure, and fail over immediately.
   - **Permanent `4xx` immediate circuit open (R2):** HTTP `401`, `402`, or `404` (invalid key, billing depleted, removed model slug) opens the target circuit immediately (`open_immediately()`) instead of waiting for `failure_threshold` retries.
   - Immediate failover (`0ms` sleep between distinct targets in pass 1) on `429`, `5xx`, `provider_error`, timeout, connection error, or truncation (`finish_reason="length"` / `stop_reason="max_tokens"`).
   - **Pass-2 `429` discipline (R5, M2):** Pass 2 MUST NOT blindly hit a `429` target 50 ms later; respect `Retry-After` or restrict fast pass-2 retries strictly to `5xx`/timeout errors.
   - Hard upper bound: total network attempts `<= len(chain) * 2` (mathematically capped by `hard_cap = min(max_total_attempts, len(chain) * 2)`). Exhaustion raises typed `LLMChainExhaustedError(role, attempts, last_error)`.
3. **Async Validator & Narrow Self-Correction Boundary (R1):**
   - `validator` in `complete_structured` MUST be `async` (`Callable[[T], Awaitable[Any]]`) so M2/M4 can invoke `DockerSandboxRunner` cleanly without blocking the event loop.
   - Narrow exception catch around `validator`: **ONLY** `PatchError`, `ValidationError`, and `LLMValidationError` feed back into the model as a self-correction prompt. Infrastructure/sandbox errors (`OSError`, Docker failure, database error, `asyncio.CancelledError`) MUST propagate immediately—never tell the LLM its patch is broken when host infrastructure failed.
4. **Explicit Truncation Gate (Standard & Streaming):**
   - Inspect `finish_reason` / `stop_reason` **before** JSON parsing or patch validation.
   - `finish_reason == "length"` or `stop_reason == "max_tokens"` (including final SSE chunk when `use_streaming=True`) immediately raises/records `LLMTruncationError` (`status="truncated"`), logs actual token usage, never calls the patch validator, and fails over to the next target.
5. **Pre-Call Daily Token Budget Guard & Rate Limiting (R5):**
   - **Reserve-then-settle accounting (R5, M2):** Before hitting the network, reserve `estimated_in + max_tokens` against both per-source daily limit and global daily token/request caps, and settle to actual usage (or `0` on transport failure) in `finally` so concurrent async calls cannot overspend. In M0, `TokenBudgetTracker` enforces reserve-then-settle in memory with typed `BudgetExceededError` (0 network requests); M2 adds SQLite persistence plus a **per-API-key RPM token bucket rate limiter**.
   - Every completed or failed attempt with API `usage` (including truncated and schema-invalid responses) settles token usage and appends an `AttemptRecord` to `router.telemetry`.
6. **Per-Target Circuit Breaker:**
   - Trips on `failure_threshold` consecutive transient provider/transport failures (`429`, `5xx`, `provider_error`, timeout, connection error; default `2`), or **immediately** on permanent `401`/`402`/`404` (R2).
   - While open during `cooldown_seconds`, skips the unhealthy target immediately (`status="circuit_open"`, 0 network requests). After cooldown elapses, permits a half-open probe; success resets state.
7. **Capability Flag & Fenced-JSON Fallback:**
   - When `target.supports_structured_output=False` (or `response_format_mode="prompt_fenced"`), `LLMRouter` omits `response_format` and `tools` from the wire payload, appends explicit ```` ```json ... ``` ```` schema instructions to the system prompt, extracts the JSON payload via fenced-block / balanced-brace parsing (`extract_json_payload`), and validates with Pydantic.
8. **Mandatory Per-Target Reasoning Budget (`ModelTarget.extra_body`):**
   - Modern OpenRouter `:free` models are hybrid reasoning models whose hidden thinking tokens count against `max_tokens`. `ModelTarget.extra_body` MUST be first-class in `model_configs` so every reasoning-capable target explicitly sets `{"reasoning": {"effort": "low"}}` or `{"reasoning": {"enabled": False}}` (see §4.1 below).

---

## 3. Local HTTP Fault-Injection Stub Verification

A real local `aiohttp` server (`spike/stub_server.py`) speaking `/v1/chat/completions` (JSON + SSE streaming) on `127.0.0.1:<ephemeral>` exercised `LLMRouter` + `openai.AsyncOpenAI(max_retries=0)` across **15 automated tests (`tests/test_spike2.py`: 15/15 PASS in 4.90s)**.

| Criterion | Test Verification | Measured Result | Verdict |
|---|---|---|---|
| SDK `max_retries=0` (no hidden retries) | Asserted `client.max_retries == 0` + stub counted exact `1` HTTP request on `429` | 1 request/attempt | **PASS** |
| `429` failover speed (`<= 2.0s`) | 10-trial wall-clock measurement across `429` → fallback healthy stub | **min `12.3ms`, median `14.1ms`, max `57.3ms`** | **PASS** |
| `500` / `503` & read timeout failover | Sequential `500 -> 503 -> 2.0s sleep (timeout_s=0.35) -> ok` | Ordered failover in `< 0.5s`, exact statuses logged | **PASS** |
| Truncation detection (`length`, `max_tokens`, SSE stream) | Non-stream `finish_reason="length"`, Anthropic `stop_reason="max_tokens"`, SSE stream ending `finish_reason="length"` | 0 calls to patch validator; all 3 logged `status="truncated"`; solo chain surfaces `LLMTruncationError` | **PASS** |
| Bounded attempts (`<= chain_len * 2`) | 2-target chain returning `503`/`500` continuously | Exact `4 == 2 * 2` HTTP requests; raises `LLMChainExhaustedError` with 4 `AttemptRecord`s | **PASS** |
| Pre-call budget guard (0 network calls) | `daily_token_budget=500` with `max_tokens=4096` | Raises `BudgetExceededError`; `len(stub.requests) == 0` | **PASS** |
| Circuit breaker open, skip & recovery | `failure_threshold=2`, `cooldown=60s`, injectable clock | Trips at failure 2; 0 HTTP calls during cooldown (`circuit_open`); half-open probe recovers at `+60s` | **PASS** |
| Capability flag fenced-JSON fallback | `supports_structured_output=False` + prose-wrapped ```` ```json ```` | Stub confirmed `"response_format" not in body`; parsed + Pydantic validated (`used_fenced_fallback=True`) | **PASS** |
| All-attempt token accounting | Attempt 1 truncated (`400+4096`), Attempt 2 syntax fail (`400+180`), Attempt 3 self-correct ok (`520+220`) | All 3 logged; `total_tokens == budget.used_today == 5,816` | **PASS** |
| Atomic rollback (never partial apply) | Syntax error, missing/ambiguous block, dry-run crash, bad record schema, unknown `retire_learning` | `SourceSpec v1` byte-for-byte identical after every failure | **PASS** |

---

## 4. Live OpenRouter Experiment (`max_tokens=4096`)

### 4.1 Critical Pilot Discovery: Reasoning Token Starvation & Upstream `429`s

During the pre-benchmark catalog probe of OpenRouter's 12 `:free` models (2026-12-09):
- **Upstream `429` saturation is real on `:free` tier:** Both `google/gemma-4-31b-it:free` and `particle-ai/particle-1:free` returned immediate `HTTP 429 - Provider returned error`, validating the architectural need for fast `< 2s` multi-provider failover.
- **Unbounded reasoning tokens cause silent `4096`-token truncation:** Eleven of twelve `:free` models are reasoning-enabled. Without explicit `extra_body.reasoning` budgeting at `max_tokens=4096`:
  - `meta/muse-ember-1.1:free` consumed **`4,094` reasoning tokens** out of `4,178` completion tokens → `finish_reason="length"` (truncated!).
  - `nvidia/nemotron-3.5-super-vl:free` consumed **`4,096` reasoning tokens** out of `4,096` completion tokens → `finish_reason="length"` in `47.18s` (0 visible JSON tokens!).
- Applying explicit per-target reasoning caps (`{"reasoning": {"effort": "low"}}` for Muse, which requires reasoning enabled; `{"reasoning": {"enabled": False}}` for Nemotron-3.5-Super-VL) cut Nemotron latency from `47.18s` to `~8.5–12.6s` and eliminated truncations completely (**0/40 truncations** across the entire benchmark).

### 4.2 Experimental Setup

- **Fixture (`spike/fixtures.py`):** Realistic 69-line Turkish university/foundation scholarship HTML extractor (`v1`, `BeautifulSoup(..., "lxml")`, Turkish month/dot date parsing, TRY stipend parsing, `urljoin`, `RecordSchema` with 6 locked fields: `id`, `title`, `deadline`, `amount_try`, `category`, `url`). Verified `4/4` exact ground-truth extraction on `v1` table HTML and **`0/4` records on all 10 `v3` DOM drift scenarios**:
  1. `v3_01_cards_grid`: table → `article.burs-karti` cards + pinned banner noise
  2. `v3_02_cards_time_data`: cards with `<time datetime>` and `data-code` / `data-stipend`
  3. `v3_03_list_group_dl`: Bootstrap `<ul>` list-group with `#code` badge and `<dl>`
  4. `v3_04_nested_meta_line`: nested wrappers with Turkish month names in combined meta text
  5. `v3_05_tailwind_data_field`: utility-class cards with `data-testid` and `data-field`
  6. `v3_06_reordered_table`: renamed/reordered table with `<small class="ilan-kodu">`
  7. `v3_07_details_accordion`: HTML5 `<details>/<summary>` accordion items
  8. `v3_08_link_wrapped_rows`: entire card wrapped inside `<a class="burs-satir-link">`
  9. `v3_09_two_col_sidebar`: two-column page with sidebar noise and `id="item-..."` prefix
  10. `v3_10_header_dl_footer`: semantic `header`/`dl`/`footer` cards
- **Models & Pacing:** `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) and `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=False`), `temperature=0.0`, `max_tokens=4096`, `response_format={"type": "json_object"}`, paced at `>= 3.6s` between calls (`< 17 req/min`, safely under the `20 req/min` free cap).
- **Paired Trials:** 2 models × (10 `full_file` + 10 `search_replace`) = **40 live trials**, saved verbatim to `spike/results/live_benchmark_results.json`.

### 4.3 Live Benchmark Table

#### Per-Model × Patch Protocol Breakdown

| Model | Patch Protocol | Trials | First-Try Valid Apply (Target `>= 90%`) | With 1 Retry (Target `>= 95%`) | Truncations @ 4096 (Target `0`) | Functional Exact Match (v3) | Mean Comp. Tokens | Total Tokens | Median Latency |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `meta/muse-ember-1.1:free` | **`search_replace`** | 10 | **10/10 (100.0%)** | **10/10 (100.0%)** | **0** | **10/10 (100.0%)** | 1,324.8 | 35,532 | 7.17s |
| `nvidia/nemotron-3.5-super-vl:free` | **`search_replace`** | 10 | **9/10 (90.0%)** | **10/10 (100.0%)** | **0** | **9/10 (90.0%)** | 993.8 | 37,499 | 12.63s |
| `meta/muse-ember-1.1:free` | `full_file` | 10 | 7/10 (70.0%)\* | 10/10 (100.0%) | 0 | 9/10 (90.0%) | 1,863.4 | 51,037 | 7.66s |
| `nvidia/nemotron-3.5-super-vl:free` | `full_file` | 10 | 8/10 (80.0%)\* | 10/10 (100.0%) | 0 | 10/10 (100.0%) | 1,487.9 | 46,273 | 16.30s |

#### Aggregate Comparison by Patch Protocol (`n = 20` paired trials each)

| Metric | `patch_extractor_blocks` (`search_replace`) | `replace_extractor_code` (`full_file`) | Winner |
|---|---:|---:|---|
| **First-Try Schema + Clean `ast.parse` Apply** | **19/20 (95.0%) — PASS** | 15/20 (75.0%)\* — FAIL | **`search_replace`** |
| **With 1 Self-Correction Retry** | **20/20 (100.0%) — PASS** | **20/20 (100.0%) — PASS** | Tie |
| **Truncations at `4096` Output Tokens** | **0 — PASS** | **0 — PASS** | Tie |
| **Block Match Failures (`not_found` / `ambiguous`)** | **0/20 (0.0%)** | N/A | **`search_replace`** |
| **Functional Repair Rate (v3 Exact 4/4 Match)** | **19/20 (95.0%)** | **19/20 (95.0%)** | Tie |
| **Mean Completion Tokens** | **1,159.3** | 1,675.7 | **`search_replace` (-30.8%)** |
| **Total Tokens (20 trials)** | **73,031** | 97,310 | **`search_replace` (-25.0%)** |
| **Median Trial Latency** | **9.89s** | 12.64s | **`search_replace` (-21.8%)** |

### 4.4 Honest Failure Audit & Live Capability-Flag Checks

1. **\*All 5 `full_file` first-try failures were `summary` length overflow, not code bugs:** Every single first-try failure in `full_file` (3 on Muse, 2 on Nemotron) failed Pydantic validation with `summary: String should have at most 300 characters`. Because rewriting an entire file led models to write ~320-char summaries and the prompt did not state the 300-char cap, all 5 failed attempt 1 and immediately recovered on attempt 2 (`20/20 = 100%`). Even adjusting for this schema artifact (widening `summary` to `max_length=500` in M0/M2), **`search_replace` still dominates on token efficiency (-30.8% output tokens), latency (-21.8%), and helper preservation**.
2. **Only 1 `search_replace` first-try failure:** `nvidia/nemotron-3.5-super-vl:free` on `v3_08_link_wrapped_rows` emitted an unmatched `)` caught immediately by `ast.parse` (`PatchSyntaxError`), and self-corrected to a `4/4` exact functional match on retry. Zero `block_not_found` or `block_ambiguous` failures occurred across all 20 trials.
3. **Why dry-run validation MUST remain part of the atomic gate (2 functional misses):**
   - `meta/muse-ember-1.1:free` + `full_file` + `v3_01_cards_grid`: passed schema + `ast.parse`, but full-file rewrite introduced a runtime `TypeError: 'NoneType' object is not callable` during dry run (whereas `search_replace` preserved the working v1 helpers and passed `10/10` exact match).
   - `nvidia/nemotron-3.5-super-vl:free` + `search_replace` + `v3_09_two_col_sidebar`: passed schema + `ast.parse` + crash-free dry run, but returned `0` records due to a selector mismatch.
   - Both cases are caught automatically before `vN+1` commit by `apply_patch_atomic(..., snapshot=v3_snapshot, enforce_min_records=True)` and M4's isolated Replay Shadow Run (`min_records` + `min_key_overlap >= 0.6`).
4. **Live fenced-JSON capability-flag verification:**
   - Tested `nvidia/nemotron-3.5-super-vl:free` with `supports_structured_output=False` (omitting `response_format` from the request). The model emitted a prose/fenced ```` ```json ... ``` ```` response (`has_fence_in_raw=True`), extracted cleanly on Attempt 1 in `8.07s` (`used_fenced_fallback=True`), applied cleanly, and achieved `4/4` exact match.
   - Tested `nvidia/nemotron-3.5-lightning:free` (which lacks `response_format` in OpenRouter's catalog): Attempt 1 returned `truncated` and Attempt 2 returned `validation_error`; `LLMRouter` recorded both attempts, never partially applied any patch, and raised `LLMChainExhaustedError` cleanly at `2 == chain_len * 2` attempts.

---

## 5. Production Implementation Contracts for M0, M2, and M4 (Incorporating Fable R1–R6)

1. **M0 (`backend/faren/llm/` & `backend/faren/sources/` & `backend/faren/records/`):**
   - Port `SourceSpecPatch` with `summary` widened to `max_length=500`, active learnings capped at `20`, `record_key: list[str]` (required schema field names only — no expression language), duplicate normalized key rejection within a run, and absolute `http://`/`https://` URL validation only (R3).
   - Define `LLMRouter` contract + deterministic `FakeLLM` (zero network, zero real SDK calls in M0) with:
     - **Async `validator`** (`Callable[[T], Awaitable[Any]]`) catching **only** `PatchError` / `ValidationError` / `LLMValidationError` for self-correction (R1).
     - **Per-call `call_deadline_s`**, **`provider_error`** handling (HTTP 200 error body / empty choices → immediate failover), and **immediate circuit open on permanent 401/402/404** (R2) — all pinned by deterministic L1 tests.
     - **Reserve-then-settle** `TokenBudgetTracker` contract ready for async concurrency (R5).
   - **Never port `exec()` dry-run into production code (R6):** `LocalTestRunner` in M0 is strictly for deterministic L1 unit tests with hand-authored test callables; LLM-authored code NEVER executes on the host.
2. **M2 (`Explorer` + Real `LLMRouter` + `DockerSandboxRunner`):**
   - Wire `openai.AsyncOpenAI(max_retries=0, timeout=float(...))` directly (v1 OpenAI-compatible / OpenRouter only; drop unverified native Anthropic adapter per R4).
   - Run all Explorer/Repairer/Analyst loops via **structured JSON action envelopes on `complete_structured`** (R4).
   - Enforce **per-API-key RPM token bucket rate limiter**, global daily request/token caps, SQLite-persisted reserve-then-settle budgets, and `Retry-After` / no-fast-pass-2 on `429` (R5).
   - Execute all LLM-authored extractors strictly inside `DockerSandboxRunner` (`ADR-001`, `--network=none`) — zero host `exec()` (R6).
   - Configure default OpenRouter `:free` chains with explicit per-model `extra_body.reasoning` caps (verified in Spike 2: `meta/muse-ember-1.1:free` with `effort="low"` and `nvidia/nemotron-3.5-super-vl:free` with `enabled=False`).
3. **M4 (`Repairer`):**
   - Default Repairer Attempt 1 to `patch_extractor_blocks` (`search_replace`) + optional `add_learning` / `retire_learning` (capped at `20` active learnings).
   - Allow at most 1 inline self-correction retry on schema/AST/block error within the `<= chain_len * 2` router cap and `call_deadline_s`; if Attempt 1 fails with `PatchOperationError` on a deeply rewritten page, escalate Attempt 2 to `replace_extractor_code`.
   - Gate `vN+1` promotion on `ast.parse` + sandboxed Replay Shadow Run (`RecordSchema`, `min_records`, `min_fill_rate >= 0.8`, `min_key_overlap >= 0.6`).
   - **Hardcoded-literal cheat defense:** Detect extractors that embed snapshot values directly as Python literals via a **second distinct snapshot check during `probation`** plus an AST literal-ratio heuristic.
   - **Honest L5 re-measurement:** Because Spike 2 used `n=10` trials per cell without full sandbox dry-run feedback, re-measure end-to-end graduation and repair rates cleanly in M7's L5 eval suite.

---

## 6. Consequences & Residual Risks

- **Positive:** Zero LangChain overhead; deterministic `< 60ms` local failover latency after `429`; 25–31% lower repair token consumption under `patch_extractor_blocks`; zero partial state corruption under truncation, syntax errors, or runtime crashes.
- **Risk — OpenRouter `:free` churn & reasoning defaults:** Free-tier model slugs and default reasoning policies change frequently upstream. **Mitigation:** Model chains and per-target `extra_body` live in SQLite `model_configs` (editable via UI in M5) rather than hardcoded constants, and the router fails over automatically on `429`/`5xx`/truncation.
- **Risk — Very large extractors (> 250 lines):** Even with `search_replace`, multi-page + PDF extractors must keep repair context concise. **Mitigation:** Truncate raw HTML snapshots sent to the Repairer to the relevant main DOM subtree (stripping `<script>`/`<style>`/`<svg>`) while preserving exact `extractor_code` verbatim for block matching.

---

## 7. Amendment 1 (Pre-M2 ABI Unification & Paid-Model Safety Guard — 2026-12-10)

Added before M2 planning (closing Opus M2 checklist items `A1`/`A3` and Fable `R2`/`R7`) without rewriting historical Spike 2 evidence above:

1. **Unified Extractor Entrypoint ABI (`validate_extractor_ast`, supersedes §2.3 step 2):**
   - All extractors—both repository built-ins (`BuiltinExtractorRunner`) and LLM-authored `ExtractorCode` (`DockerSandboxRunner`)—implement the single synchronous entrypoint:
     ```python
     def extract(reader, log) -> list[dict[str, Any]]:
         ...
     ```
   - `validate_extractor_ast(code)` MUST require a top-level synchronous `def extract(reader, log):` accepting **exactly two positional arguments** (`len(posonlyargs) + len(args) == 2`, `vararg is None`, and zero required keyword-only arguments without defaults). Single-argument `def extract(bundle):`, zero-argument, 3+-argument, `*args`, or `async def extract(...)` signatures MUST fail with `PatchSyntaxError`.
   - Inside `DockerSandboxRunner`, the baked-in container-only harness (`/opt/faren/harness.py`, from `backend/faren/sandbox/image/harness.py`, never imported by host code) implements the minimal duck-typed `SnapshotReader` surface over `/in/manifest.json` and `/in/files/...`, invokes `extract(reader, log)`, and writes `/out/output.json` and `/out/logs.jsonl`.
2. **Default `:free`-Only Paid-Model Safety Guard (`A3`, `R7d`):**
   - Enforced **both** at config load AND at `LLMRouter.complete_structured` invoke time (protecting future dynamic `model_configs` edits).
   - For all non-`fake` provider targets (`openrouter`, `openai_compat`), any remote model slug that does not end with `:free` MUST be rejected unless `FAREN_ALLOW_PAID_MODELS=1` is explicitly set in the environment.
   - Narrow per-target loopback exemption: `openai_compat` targets whose `base_url` points strictly to a loopback host (`127.0.0.1`, `localhost`, `[::1]`, e.g., local Ollama or offline test stubs) are exempted per target without disabling the global paid-model guard.
3. **M2b Concrete `LLMRouter` Contracts (`A3`, `R7`):**
   - SQLite migration `0003_llm_budget.sql` introduces `llm_budget_ledger` (single-`db.run` atomic reserve-then-settle for both per-source and global UTC daily caps) and `model_configs`. Startup crash sweep marks stale `state='reserved'` rows as **`state='expired'`** with `settled_tokens = reserved_tokens` (conservative spend cap—never releasing unknown in-flight calls back to 0). Network attempts failing without provider `usage` settle conservatively to `estimated_prompt_tokens` (`0` only when the call never hit the network).
   - Per-API-key RPM token bucket pacing runs strictly in memory (single-process v1) with an injectable monotonic clock.
   - `Retry-After` (delta-seconds and HTTP-date): pass-1 `429` immediately fails over to the next target without sleeping; if `Retry-After` fits within remaining `call_deadline_s`, sleep/retry occurs only in pass 2 after the rest of the chain is exhausted. Otherwise (exceeds deadline or no `Retry-After`), skip that target in pass 2 (fast pass-2 retries remain restricted to `5xx`/timeout/connection errors).
   - Synthetic API key redaction MUST be verified by L1 tests across logs, SSE events, `AttemptRecord` telemetry, exception strings, and L2 cassettes.
