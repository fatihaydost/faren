# M2a: Hardened Docker Sandbox & Runner Dispatch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Faren's production hardened `--network=none` `DockerSandboxRunner` (ADR-001 Option A), unified `def extract(reader, log)` container harness, `DispatchingSandboxRunner`, instance-scoped orphan reaper, shared 3-runner contract parity, full L3 real-Docker negative security suite, and mandatory GitHub Actions `l3-docker` CI gate (`0 skipped`).

**Architecture:** Extractors share a single duck-typed `def extract(reader, log) -> list[dict]` ABI across `BuiltinExtractorRunner`, `LocalTestRunner`, and `DockerSandboxRunner`. Inside Docker, a baked-in image-resident harness (`/opt/faren/harness.py`) reads `/in/manifest.json` + `/in/files/...`, runs `/in/extractor.py`, and writes `/out/output.json` and `/out/logs.jsonl` onto pre-created single-file bind mounts under a `--read-only` `/out` directory (`0555`), bounded by `RLIMIT_FSIZE`, `--memory=512m --memory-swap=512m`, `--pids-limit=64`, `--log-driver=none`, and non-colliding `--user 10001:10001`. Host code invokes `docker` via `asyncio.create_subprocess_exec` pinned to the verified local Image ID, enforces an app-wide `asyncio.Semaphore(2)`, inspects `State.OOMKilled` unconditionally (even on exit `0`), and degrades gracefully to `SandboxStatus="sandbox_unavailable"` (no health drift) when Docker is absent.

**Tech Stack:** Python 3.12+, `uv`, `ruff`, `mypy --strict`, Pydantic v2, Docker CLI (`asyncio.create_subprocess_exec`), `beautifulsoup4`, `lxml`, `pdfplumber` (MIT), `pypdfium2` (Apache-2.0), GitHub Actions (`ubuntu-latest`).

**Spec:** `docs/spec/architecture.md` (Approved v1.4, §2.2, §3.1–§3.3, §5.1, §6 M2a), `docs/adr/001-docker-sandbox-transport.md`, `docs/adr/002-llm-router-patch-protocol.md` (Amendment 1).

## Global Constraints

- **Scope boundary (`A9`):** M2a adds **zero** SQLite migrations, **zero** `pyproject.toml` runtime dependency changes, and **zero** OpenAPI (`frontend/openapi.json`) or frontend (`frontend/`) edits.
- **Unified ABI (`A1`, `R2`, ADR-002 Amendment 1):** Synchronous top-level `def extract(reader, log) -> list[dict[str, Any]]` accepting exact 2 positional parameters (`len(posonlyargs) + len(args) == 2`, `vararg is None`, zero required keyword-only parameters without defaults).
- **Zero host dynamic execution (`R2`):** Host production code under `backend/faren/` (excluding `faren/testing/` and container-only non-package assets under `backend/faren/sandbox/image/`) MUST contain zero `exec(`, `eval(`, `compile(`, or `importlib` calls and MUST NEVER import `faren.sandbox.image`.
- **Mandatory Docker flag set (`ADR-001 Amendment 1`):** `--pull=never`, `--name faren-sb-<run_id>`, `--label faren.sandbox=1`, `--label faren.sandbox.instance=<id>`, `--log-driver=none`, `--network=none`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`, `--user 10001:10001`, `--memory=512m`, `--memory-swap=512m`, `--cpus=1`, `--pids-limit=64`, `--ulimit fsize=10485760:10485760`, `-v <run_dir>/in:/in:ro`, `-v <run_dir>/output.json:/out/output.json:rw`, `-v <run_dir>/logs.jsonl:/out/logs.jsonl:rw`, NO `--rm`, NO `docker.sock`, launched by **verified local Image ID** (`sha256:...`).
- **Docker CLI safety (`A-R1`, `A-R3`):** Every auxiliary `docker` CLI call (`image inspect`, `inspect`, `ps`, `kill`, `rm -f`) enforces a fixed timeout (`default 10s`); container exit classification inspects `{{json .State}}` (`Status`, `ExitCode`, `OOMKilled`, `Error`) so CLI `125`/`126`/`127` / daemon failures map to `sandbox_unavailable`, never `extractor_error`.
- **Platform lock scope (`a5`):** `backend/faren/sandbox/image/requirements.lock` targets Linux `x86_64` (matching our local host and GitHub `ubuntu-latest`); ARM64 builds require regenerating the lock for `aarch64-unknown-linux-gnu`.
- **Non-Docker test isolation (`A-R3`):** `backend/tests/conftest.py` installs an autouse fixture blocking access to the real `docker` binary for all tests NOT marked `@pytest.mark.docker`, guaranteeing `pytest -m "not docker and not llm_live"` produces identical results whether Docker is installed/running or absent.
- **Run-dir permissions (`ADR-001` R2):** `run_dir` `0700`, `run_dir/in` `0755`, files under `run_dir/in` `0644`, `run_dir/output.json` and `run_dir/logs.jsonl` `0666` inside `0700` `run_dir`.
- **Verification discipline:** `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy --strict backend`, `uv run pytest -m "not docker and not llm_live" -rs` (`0 skipped`), `uv run pytest -m docker -v -rs` (`0 skipped`). Zero AI attribution trailers in commit messages.

## Review Focus

1. **Silent child-process OOM under cgroup v2 (`exit_code == 0`, `State.OOMKilled == true`):** Host MUST run `docker inspect` unconditionally even when exit code is `0` and classify as `status="oom_killed"`, `oom_killed=True`, `records=[]` (pinned in Task 6 & Task 10).
2. **Tag-swap TOCTOU & missing/mismatched sandbox image (`R6`):** `DockerSandboxRunner` MUST inspect `.Id`, verify against `FAREN_SANDBOX_IMAGE_DIGEST` if set, and pass the verified `sha256:...` Image ID to `docker run`; missing or mismatched images return `sandbox_unavailable` with an actionable `uv run faren sandbox build` message without auto-pulling (pinned in Task 3 & Task 6).
3. **Cross-instance orphan reaper safety (`n2`):** Two runner instances with different `run_base_dir`s MUST carry distinct `faren.sandbox.instance` labels so `reap_orphans()` on instance A never kills active containers or deletes `run_dir`s owned by instance B (pinned in Task 7 & Task 10).
4. **Hostile JSON / `stdout`-flood / symlink-escape payloads (`ADR-001` R1, R3):** Deeply nested JSON (`RecursionError`), giant integers (`>4300` digits), `NaN`/`Infinity`, non-dict elements, or `>max_records` MUST map cleanly to `validation_error`; `>max_output_bytes` MUST fail at `stat()` before reading; multi-MiB stdout flood MUST cap host memory at `64 KiB` without disk growth (pinned in Task 5 & Task 10).
5. **Docker daemon stopped / unreachable during app startup and run (`A7`, `n1`):** FastAPI lifespan MUST still start cleanly, `builtin` sources MUST succeed, and `code` sources MUST finish with `RunStatus="interrupted"` + sanitized `"sandbox_unavailable: ..."` `error_message` while keeping `health_state` and `consecutive_suspect_runs` completely unchanged (pinned in Task 8).

---

### Task 1: Unified `def extract(reader, log)` AST Gate & Container Harness (`A1`, `R2`)

**Files:**
- Modify: `backend/faren/sources/patch.py`
- Modify: `backend/tests/test_sources_patch.py`
- Modify: `backend/faren/sandbox/base.py`
- Create: `backend/faren/sandbox/image/harness.py` (no `__init__.py` in `sandbox/image/`!)
- Test: `backend/tests/test_sandbox_harness.py`

**Interfaces:**
- Consumes: `SnapshotBundle` / `SnapshotDoc` / `CapturedXHR` schema from `faren.sources.models`; `SandboxStatus` in `faren.sandbox.base`.
- Produces:
  - `SandboxStatus` extended with `"sandbox_unavailable"` in `backend/faren/sandbox/base.py`.
  - `validate_extractor_ast(code: str) -> ast.Module` in `backend/faren/sources/patch.py` requiring top-level synchronous `def extract(reader, log):` with **exact 2 positional args** (`len(posonlyargs) + len(args) == 2`, `vararg is None`, zero required keyword-only args without defaults).
  - Container-only CLI script `backend/faren/sandbox/image/harness.py` accepting `--in-dir` (default `/in`) and `--out-dir` (default `/out`), implementing stdlib-only frozen duck-typed `SnapshotReader` (`bundle`, `read_bytes`, `read_text`, path confinement under `<in_dir>/files/`), loading `<in_dir>/extractor.py` via `sys.path.append(str(in_dir))` + `import extractor`, invoking `extract(reader, log)`, validating output shape/JSON-serializability/record count, and writing JSON list to `<out_dir>/output.json` and JSONL entries `{"level", "message"}` to `<out_dir>/logs.jsonl`.
  - **Locked harness exit-code contract:** `0` = valid JSON list written to `/out/output.json`; `1` = extractor import/runtime exception (`extractor_error`); `65` (`EXIT_VALIDATION_ERROR`) = `extract()` returned non-list, non-dict item, non-string dict key, non-JSON-serializable / `NaN` / cyclic / giant-int (`>4300` digits) value, or `len(records) > max_records` (`validation_error`); `66` (`EXIT_OVERSIZED_OUTPUT`) = `OSError(errno.EFBIG)` while writing `/out/output.json` (`oversized_output`).

- [ ] **Step 1: Write failing tests for 2-arg AST gate, `sandbox_unavailable` status, and container harness subprocess execution**
  - Update `backend/tests/test_sources_patch.py`: assert `def extract(reader, log):` and `def extract(r, l, /):` pass; assert `def extract(bundle):`, `def extract():`, `def extract(a, b, c):`, `def extract(*args):`, `def extract(reader, log, *, req):`, and `async def extract(reader, log):` all raise `PatchSyntaxError`.
  - Create `backend/tests/test_sandbox_harness.py`: invoke `sys.executable backend/faren/sandbox/image/harness.py --in-dir <tmp>/in --out-dir <tmp>/out` covering: (a) happy path reading `reader.bundle.documents[0]` + `read_text` + `read_bytes` + `log("info", ...)` producing exact `/out/output.json` and `/out/logs.jsonl` with exit `0`; (b) path traversal `reader.read_text("../escape.txt")` failing with exit `1` + `ValueError` on stderr; (c) immutable `reader.bundle` rejecting attribute mutation; (d) extractor raising `RuntimeError` preserving prior `logs.jsonl` and exit `1`; (e) bad return shapes (dict, non-dict item, non-str key, `object()`, `math.nan`, cyclic dict, `10**5000`, `>max_records`) all exiting with code `65` (`EXIT_VALIDATION_ERROR`) and descriptive stderr; (f) `SandboxRunResult(status="sandbox_unavailable", exit_code=-1, duration_s=0.0)` validates cleanly.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_sources_patch.py backend/tests/test_sandbox_harness.py -v`
  Expected: FAIL (old 1-arg AST rule, missing `sandbox_unavailable`, missing `harness.py`).

- [ ] **Step 3: Implement AST 2-arg gate, `sandbox_unavailable`, and `harness.py`**
  - Add `"sandbox_unavailable"` to `SandboxStatus` in `backend/faren/sandbox/base.py`.
  - Tighten `validate_extractor_ast` in `backend/faren/sources/patch.py` to require exact 2 positional parameters, `vararg is None`, and all keyword-only parameters having defaults (`all(d is not None for d in extract_fn.args.kw_defaults)`). Update existing valid test fixtures in `backend/tests/test_sources_patch.py` to `def extract(reader, log):`.
  - Implement `backend/faren/sandbox/image/harness.py` with zero third-party/host imports (stdlib only: `argparse`, `dataclasses`, `datetime`, `json`, `os`, `pathlib`, `posixpath`, `sys`, `traceback`), fully annotated so both `ruff check .` and `mypy --strict backend` pass cleanly on standalone scripts under `backend/faren/sandbox/image/` (`a6`; note: `sandbox/image/` has no `__init__.py` and `mypy` checks standalone files cleanly with `explicit_package_bases = true` — verify with `uv run mypy --strict backend`!). Ensure `reader.bundle` exposes `bundle_id`, `source_id`, `fetched_at` (parsed UTC `datetime` matching host `SnapshotBundle.fetched_at`), and `documents` (each with `url`, `content_type`, `status_code`, `sha256`, `raw_bytes_path`, `captured_xhr`). Enforce relative normalized POSIX path check + `O_NOFOLLOW` containment inside `<in_dir>/files/`. Flush `logs.jsonl` line-by-line so logs emitted before an exception survive crashes. Serialize `output.json` with `allow_nan=False`.

- [ ] **Step 4: Run tests and full static checks**
  Run: `uv run pytest backend/tests/test_sources_patch.py backend/tests/test_sandbox_harness.py -v -rs && uv run mypy --strict backend && uv run ruff check .`
  Expected: PASS (`0 skipped`).

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): unify extract(reader, log) ABI, add container harness and sandbox_unavailable status"`

---

### Task 2: Locked-Inputs Sandbox Image (`Dockerfile`, Hash Lock, License Allowlist) & `faren sandbox build` CLI (`A2`, `R6`)

**Files:**
- Create: `backend/faren/sandbox/image/requirements.in`
- Create: `backend/faren/sandbox/image/requirements.lock` (generated with `--generate-hashes` for Python 3.12 Linux x86_64/universal wheels)
- Create: `backend/faren/sandbox/image/license_allowlist.json`
- Create: `backend/faren/sandbox/image/license_audit.py`
- Create: `backend/faren/sandbox/image/Dockerfile`
- Create: `backend/faren/sandbox/image_builder.py`
- Modify: `backend/faren/__main__.py`
- Test: `backend/tests/test_sandbox_image_builder.py`

**Interfaces:**
- Consumes: `backend/faren/sandbox/image/harness.py` (Task 1).
- Produces:
  - `FAREN_SANDBOX_IMAGE_ENV = "FAREN_SANDBOX_IMAGE"`, `FAREN_SANDBOX_IMAGE_DIGEST_ENV = "FAREN_SANDBOX_IMAGE_DIGEST"`, `DEFAULT_SANDBOX_IMAGE_REPO = "faren-sandbox"`, `SANDBOX_IMAGE_DIR: Path` in `backend/faren/sandbox/image_builder.py`.
  - `resolve_default_image_tag(repo_root: Path | None = None) -> str` (returns `faren-sandbox:<short-sha>` when git SHA available, else `faren-sandbox:dev`).
  - `validate_license_allowlist(installed: Mapping[str, str], allowlist: Mapping[str, str]) -> list[str]` (pure function returning list of violation messages for any unlisted package or non-approved license).
  - `build_sandbox_image(*, tag: str | None = None, also_tag_latest: bool = True, no_cache: bool = False) -> BuiltSandboxImage(tag: str, image_id: str)` invoking `docker build` and `docker image inspect --format '{{.Id}}'`.
  - CLI subcommand `uv run faren sandbox build [--tag TAG] [--no-cache]` printing built tag and `sha256:...` Image ID.

- [ ] **Step 1: Write failing L1 tests for license allowlist logic, Dockerfile invariants, and CLI arg parsing**
  - Create `backend/tests/test_sandbox_image_builder.py`:
    - `test_license_allowlist_rejects_unknown_and_copyleft_packages`: unlisted package (`pymupdf`) fails even if metadata is empty; GPL/AGPL entry fails; approved permissive licenses (`MIT`, `MIT-0`, `MIT-CMU`, `HPND`, `BSD-2-Clause`, `BSD-3-Clause`, `Apache-2.0`, `PSF-2.0`, and `OR`/`/` combinations thereof per `a3`) pass for allowlisted packages.
    - `test_dockerfile_pins_base_digest_uses_require_hashes_and_nonroot_uid`: asserts `Dockerfile` matches regex `r"^FROM python:3\.12-slim@sha256:[0-9a-f]{64}$"` (`a2` — verifies digest-pinned form rather than hardcoding a single mutable digest in tests), `--require-hashes`, `license_audit.py`, `chmod 0555 /out`, `USER 10001:10001`, `ENTRYPOINT ["python3", "/opt/faren/harness.py"]`.
    - `test_cli_parses_sandbox_build_subcommand`: `parse_args(["sandbox", "build", "--tag", "faren-sandbox:test", "--no-cache"])` returns `command="sandbox"`, `sandbox_command="build"`, `tag="faren-sandbox:test"`, `no_cache=True`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_sandbox_image_builder.py -v`
  Expected: FAIL.

- [ ] **Step 3: Author `requirements.in`, generate `requirements.lock` (`--generate-hashes`), write `license_allowlist.json`, `license_audit.py`, `Dockerfile`, `image_builder.py`, and CLI wiring**
  - Pin runtime sandbox packages (`beautifulsoup4`, `lxml`, `pdfplumber`, `pypdfium2`, `pydantic`) using `uv pip compile --python-version 3.12 --python-platform x86_64-unknown-linux-gnu --generate-hashes backend/faren/sandbox/image/requirements.in -o backend/faren/sandbox/image/requirements.lock`.
  - Populate `license_allowlist.json` with every package in `requirements.lock` (plus base-image `pip`/`wheel`/`setuptools` if present in `python:3.12-slim`, verified directly during `docker build`).
  - `Dockerfile` copies `requirements.lock`, installs with `pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.lock`, runs `python3 /opt/faren/license_audit.py /opt/faren/license_allowlist.json`, creates `/out` (`0555`) with empty `/out/output.json` & `/out/logs.jsonl`, creates UID/GID `10001:10001` (`faren`), sets `HOME=/tmp`, `PYTHONDONTWRITEBYTECODE=1`, `USER 10001:10001`, `ENTRYPOINT ["python3", "/opt/faren/harness.py"]`.
  - Note: `image_builder.py` uses `subprocess.run(["docker", ...])` strictly for CLI `faren sandbox build` (NEVER `exec`/`eval`/`compile`/`importlib`; verify `test_sandbox_contract.py` allows `subprocess` ONLY in `image_builder.py` or use `asyncio.run` + `asyncio.create_subprocess_exec` so ZERO `subprocess` import exists anywhere in `faren/sandbox/`!). **Decision: use `asyncio.create_subprocess_exec` inside `image_builder.py` too, keeping `import subprocess` completely absent from `backend/faren/sandbox/`!**

- [ ] **Step 4: Build real Docker image via `uv run faren sandbox build` and run L1 tests**
  Run: `uv run faren sandbox build && uv run pytest backend/tests/test_sandbox_image_builder.py -v -rs`
  Expected: Image builds cleanly, build-time license allowlist passes, prints `faren-sandbox:<sha>` and `sha256:...` Image ID, tests PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): add locked-inputs Dockerfile, license allowlist audit, and faren sandbox build CLI"`

---

### Task 3: Pure `build_docker_argv` Golden Tests & `DockerSandboxConfig` (`ADR-001` §3, `R6`, `n2`)

**Files:**
- Create: `backend/faren/sandbox/docker_config.py`
- Test: `backend/tests/test_sandbox_docker_unit.py`

**Interfaces:**
- Consumes: `FAREN_SANDBOX_IMAGE_ENV`, `FAREN_SANDBOX_IMAGE_DIGEST_ENV` (Task 2).
- Produces:
  - `SANDBOX_LABEL_KEY = "faren.sandbox"`, `SANDBOX_INSTANCE_LABEL_KEY = "faren.sandbox.instance"`, `CONTAINER_UID_GID = "10001:10001"`, `DEFAULT_DOCKER_MEMORY = "512m"`, `DEFAULT_DOCKER_CPUS = "1"`, `DEFAULT_DOCKER_PIDS_LIMIT = 64`, `DEFAULT_DOCKER_FSIZE_BYTES = 10_485_760`, `DEFAULT_STDIO_CAPTURE_BYTES = 65_536`.
  - `DockerSandboxConfig(BaseModel)` (`frozen=True`, `extra="forbid"`): `image_ref: str`, `expected_image_id: str | None`, `run_base_dir: Path`, `instance_id: str` (derived via `compute_instance_label(run_base_dir)` = `sha256(str(run_base_dir.resolve()))[:12]`), `memory: str = "512m"`, `cpus: str = "1"`, `pids_limit: int = 64`, `fsize_bytes: int = 10_485_760`, `tmpfs_size: str = "64m"`, `max_stdio_bytes: int = 65_536`, `docker_bin: str = "docker"`.
  - `validate_image_id(image_id: str) -> str` (requires `^sha256:[0-9a-f]{64}$`).
  - `build_docker_argv(*, container_name: str, verified_image_id: str, run_dir: Path, config: DockerSandboxConfig) -> list[str]` (pure function).

- [ ] **Step 1: Write failing golden test asserting EVERY mandatory `ADR-001 Amendment 1` flag verbatim**
  - Create `backend/tests/test_sandbox_docker_unit.py`:
    - `test_build_docker_argv_matches_adr001_flags_verbatim`: asserts exact ordered flag list including `--pull=never`, `--name`, `--label faren.sandbox=1`, `--label faren.sandbox.instance=<id>`, `--log-driver=none`, `--network=none`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`, `--user 10001:10001`, `--memory=512m`, `--memory-swap=512m`, `--cpus=1`, `--pids-limit=64`, `--ulimit fsize=10485760:10485760`, `-v <run_dir>/in:/in:ro`, `-v <run_dir>/output.json:/out/output.json:rw`, `-v <run_dir>/logs.jsonl:/out/logs.jsonl:rw`, and final positional argument is `verified_image_id` (`sha256:...`); asserts `"--rm"` and `"docker.sock"` are NOT in argv.
    - `test_build_docker_argv_rejects_mutable_tag_or_invalid_container_name`: passing `"faren-sandbox:latest"` instead of `sha256:...` raises `ValueError`; invalid `container_name` raises `ValueError`.
    - `test_compute_instance_label_is_deterministic_and_distinct_per_base_dir`: two distinct directories yield distinct 12-char hex labels.

- [ ] **Step 2: Run test to verify failure**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -v`
  Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/sandbox/docker_config.py`**
  Implement `DockerSandboxConfig`, `compute_instance_label`, `validate_image_id`, `build_container_name(run_id)`, and `build_docker_argv`. Ensure `fsize` uses `min(config.fsize_bytes, ...)` or exact `config.fsize_bytes` and never emits `--rm`.

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): add DockerSandboxConfig and pure ADR-001 build_docker_argv with golden tests"`

---

### Task 4: Per-Run Directory Staging & Permissions (`ADR-001` R2)

**Files:**
- Create: `backend/faren/sandbox/run_dir.py`
- Modify: `backend/tests/test_sandbox_docker_unit.py`

**Interfaces:**
- Consumes: `SnapshotBundle`, `SnapshotReader` (`faren.sandbox.base`), `ExtractorCode` (`faren.sources.models`).
- Produces:
  - `StagedRunDir(dataclass, frozen=True)`: `run_dir: Path`, `in_dir: Path`, `files_dir: Path`, `manifest_path: Path`, `extractor_path: Path`, `output_path: Path`, `logs_path: Path`.
  - `prepare_run_dir(*, run_base_dir: Path, run_id: str, extractor_source: str, bundle: SnapshotBundle, reader: SnapshotReader, max_records: int) -> StagedRunDir`
  - `cleanup_run_dir(run_dir: Path) -> None` (best-effort `shutil.rmtree(ignore_errors=True)`).

- [ ] **Step 1: Write failing real-filesystem permission & staging tests**
  - Add to `backend/tests/test_sandbox_docker_unit.py`:
    - `test_prepare_run_dir_sets_adr001_r2_permissions_and_writes_manifest`: stages a real `SnapshotBundle` (with nested relative doc path + `captured_xhr`), asserts `stat.S_IMODE(run_dir.stat().st_mode) == 0o700`, `in_dir == 0o755`, `files_dir` and subdirs `0o755`, `manifest.json` / `extractor.py` / snapshot files `0o644`, `output.json` & `logs.jsonl` `0o666` (explicitly applying `os.chmod` after creation so process `umask` cannot strip world-write bits needed by container UID `10001`), verifies `manifest.json` matches spec §3.2 schema, and verifies `cleanup_run_dir` removes the directory cleanly.

- [ ] **Step 2: Run test to verify failure**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -k prepare_run_dir -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `prepare_run_dir` and `cleanup_run_dir` in `backend/faren/sandbox/run_dir.py`**
  Copy snapshot bytes strictly via `reader.read_bytes(...)` for each `doc` and each `doc.captured_xhr`, validating relative POSIX paths and confining writes under `files_dir`. Explicitly `os.chmod` every created directory and file (`0o700`, `0o755`, `0o644`, `0o666`) so `umask` never breaks UID `10001` access on dev laptops or CI runners. Clean up `run_dir` on any staging exception.

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): stage isolated per-run directories with ADR-001 R2 permissions"`

---

### Task 5: Hardened Host Output Reader & JSON Parsing (`ADR-001` R3)

**Files:**
- Modify: `backend/faren/sandbox/run_dir.py`
- Modify: `backend/tests/test_sandbox_docker_unit.py`

**Interfaces:**
- Consumes: `SandboxLogEntry`, `SandboxStatus` (`faren.sandbox.base`).
- Produces:
  - `ParsedSandboxOutput(dataclass, frozen=True)`: `status: Literal["ok", "validation_error", "oversized_output"]`, `records: list[dict[str, Any]]`, `logs: list[SandboxLogEntry]`, `error_detail: str`.
  - `read_sandbox_outputs(*, output_path: Path, logs_path: Path, max_output_bytes: int, max_records: int, max_log_bytes: int = 1_048_576, max_log_entries: int = 1_000) -> ParsedSandboxOutput`

- [ ] **Step 1: Write failing L1 tests for every `ADR-001` R3 hostile payload class**
  - Add to `backend/tests/test_sandbox_docker_unit.py`:
    - `test_read_sandbox_outputs_happy_path_and_logs`: valid JSON list + valid JSONL logs -> `status="ok"`.
    - `test_read_sandbox_outputs_stat_oversized_before_read`: file size `max_output_bytes + 1` returns `status="oversized_output"`, `records=[]`; exact `max_output_bytes` returns `"ok"`.
    - `test_read_sandbox_outputs_rejects_symlinks_non_regular_files_and_hostile_json_payloads`: (a) symlink at `output_path` or `logs_path` rejected via `O_NOFOLLOW` + regular-file `fstat` (`a4`); (b) deeply nested JSON (`"[" * 2000 + "]" * 2000`, `RecursionError`), (c) giant integer string (`10**5000`, `sys.set_int_max_str_digits` `ValueError`), (d) `NaN`/`Infinity`, (e) non-list JSON object, (f) list containing non-dict item, (g) `len(records) > max_records`, (h) truncated/invalid JSON, (i) invalid UTF-8 bytes, (j) empty `output.json` -> ALL return `status="validation_error"`, `records=[]`, non-empty `error_detail`.
    - `test_read_sandbox_outputs_tolerates_corrupt_or_oversized_logs_gracefully`: oversized/malformed lines in `logs.jsonl` are bounded/skipped without crashing host or rejecting valid records.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -k read_sandbox_outputs -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `read_sandbox_outputs` in `backend/faren/sandbox/run_dir.py`**
  Open `output_path` with `os.open(..., os.O_RDONLY | os.O_NOFOLLOW)`, verify `stat.S_ISREG(os.fstat(fd).st_mode)`, check `st_size > max_output_bytes`, AND perform bounded read `f.read(max_output_bytes + 1)` (`a4` — eliminates TOCTOU growth after `fstat`!). Apply the same `O_NOFOLLOW` + `S_ISREG` + bounded read to `logs_path`. Parse with `json.loads(..., parse_constant=_reject_non_finite)` catching `(UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError, MemoryError)` -> `validation_error`. Verify `isinstance(parsed, list)`, `len(parsed) <= max_records`, and every item is `dict` with `str` keys. Read `logs.jsonl` bounded to `max_log_bytes` and `max_log_entries`, parsing each valid line into `SandboxLogEntry`.

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): add hardened host output reader with stat cap and hostile JSON guards"`

---

### Task 6: `DockerSandboxRunner.run` Core Lifecycle (`timeout`, Unconditional `OOMKilled`, `finally: docker rm -f`, 64 KiB Pipe Cap, `sandbox_unavailable`)

**Files:**
- Create: `backend/faren/sandbox/docker_runner.py`
- Modify: `backend/tests/test_sandbox_docker_unit.py`

**Interfaces:**
- Consumes: `DockerSandboxConfig`, `build_docker_argv` (Task 3); `prepare_run_dir`, `cleanup_run_dir`, `read_sandbox_outputs` (Tasks 4–5); `SandboxRunner`, `SandboxRequest`, `SandboxRunResult`, `SandboxConfigurationError`, `SnapshotReader` (`faren.sandbox.base`).
- Produces:
  - `DockerSandboxRunner` implementing `SandboxRunner`:
    - `__init__(self, config: DockerSandboxConfig, reader_factory: Callable[[SnapshotBundle], SnapshotReader], *, semaphore: asyncio.Semaphore | None = None, cli_timeout_s: float = 10.0, max_stderr_tail_chars: int = 4_096, clock: Callable[[], float] | None = None, exec_fn: ... | None = None)`
    - `async def run(self, request: SandboxRequest) -> SandboxRunResult`
    - Rejects non-`ExtractorCode` with `SandboxConfigurationError`.
    - Every auxiliary `docker` CLI call (`image inspect`, `inspect`, `ps`, `kill`, `rm -f`) enforces `cli_timeout_s` (kills stalled CLI subprocess on expiry — `A-R3`).
    - Inspects image ID (`docker image inspect --format '{{.Id}}' <image_ref>`), enforces `config.expected_image_id` match (returns `status="sandbox_unavailable"` with clear `uv run faren sandbox build` message on missing image, daemon unreachable/timed-out, or ID mismatch).
    - Reads stdout/stderr pipes via bounded `read_bounded_stream(stream, max_bytes=config.max_stdio_bytes)` draining excess bytes without buffering them into RAM.
    - Enforces `request.timeout_s` **after** semaphore acquisition (`A-R4`) via `asyncio.wait_for`; on timeout issues bounded `docker kill <name>` (ignoring error if container was never created) AND terminates/waits the `docker run` client subprocess (`A-R4`), returning `status="timeout"`, `exit_code=137`, `oom_killed=False`.
    - **State-based classification (`A-R1`):** On normal exit (EVEN `exit_code == 0`!), runs one bounded `docker inspect --format '{{json .State}}' <name>` extracting `Status`, `ExitCode`, `OOMKilled`, and `Error`:
      - If `inspect` fails (e.g., `"No such container"` after CLI exit `125`/`126`/`127`), or `State.Status == "created"` (never started), or `State.Error` is non-empty -> `status="sandbox_unavailable"` (NEVER `extractor_error` / drift!).
      - Else if `State.OOMKilled is True` (even when `State.ExitCode == 0`!) -> `status="oom_killed"`, `oom_killed=True`, `records=[]` (Review Focus #1!).
      - Else if `State.ExitCode == 65` -> `validation_error` (preserving captured `logs.jsonl` and `stderr_tail`).
      - Else if `State.ExitCode == 66` -> `oversized_output`.
      - Else if `State.ExitCode != 0` -> `extractor_error`.
      - Else (`State.ExitCode == 0`) -> host `read_sandbox_outputs(...)` (re-validating output size, `O_NOFOLLOW`, JSON, and `max_records` independently!).
    - In `finally:`, ALWAYS removes active container tracking, runs bounded `asyncio.shield(_bounded_docker_rm(name, timeout=cli_timeout_s))` (never hangs indefinitely — `A-R3`!), and calls `cleanup_run_dir(staged.run_dir)`.

- [ ] **Step 1: Write failing L1 unit tests (using fake `exec_fn` subprocess double — no real Docker yet) for every lifecycle branch**
  - Add to `backend/tests/test_sandbox_docker_unit.py`:
    - `test_docker_runner_rejects_builtin_extractor_ref`: raises `SandboxConfigurationError`.
    - `test_docker_runner_returns_sandbox_unavailable_when_daemon_down_or_image_missing_or_digest_mismatch`: all 3 return `status="sandbox_unavailable"`, `records=[]`, actionable `stderr_tail` mentioning `faren sandbox build` (for missing image) or digest mismatch; zero `docker run` executed.
    - `test_docker_runner_classifies_cli_125_without_container_as_sandbox_unavailable_but_extractor_exit_125_as_extractor_error` (`A-R1`!).
    - `test_docker_runner_bounds_stalled_helper_cli_calls_without_hanging` (`A-R3`: hanging `docker image inspect` or hanging `docker rm -f` aborts within `cli_timeout_s=0.05` and kills child process!).
    - `test_docker_runner_checks_oom_killed_even_on_exit_zero`: fake container exits `0` AND writes valid output, fake `docker inspect` returns `{"Status":"exited","ExitCode":0,"OOMKilled":true,"Error":""}` -> runner returns `status="oom_killed"`, `oom_killed=True`, `records=[]`, and STILL runs `docker rm -f` + deletes `run_dir`.
    - `test_docker_runner_timeout_kills_container_and_client_process_and_cleans_up`: fake container stalls past `timeout_s=0.05` -> runner invokes `docker kill`, terminates/reaps `docker run` client proc, invokes `docker rm -f`, deletes `run_dir`, returns `status="timeout"`, `exit_code=137`, `oom_killed=False`.
    - `test_docker_runner_caps_stdout_stderr_capture_at_max_stdio_bytes`: fake process streams 512 KiB to stdout/stderr -> runner returns bounded `stderr_tail` without retaining 512 KiB.
    - `test_docker_runner_launches_verified_image_id_not_tag`: asserts `docker run` argv receives exact `sha256:...` returned by `docker image inspect`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -k docker_runner -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `DockerSandboxRunner` in `backend/faren/sandbox/docker_runner.py`**
  Implement async `exec_fn` default (`asyncio.create_subprocess_exec`), bounded stream drainer (`_drain_stream_capped`), Image ID inspection + verification, `run()` with `try`/`finally` cleanup (`asyncio.shield` on `docker rm -f` so caller cancellation also removes the container!).

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): implement DockerSandboxRunner core lifecycle with OOM inspect and cleanup"`

---

### Task 7: Global `Semaphore(2)`, Instance-Scoped Startup Orphan Reaper & Shutdown Cleanup (`A7`, `n2`)

**Files:**
- Modify: `backend/faren/sandbox/docker_runner.py`
- Modify: `backend/tests/test_sandbox_docker_unit.py`

**Interfaces:**
- Consumes: `DockerSandboxRunner`, `SANDBOX_LABEL_KEY`, `SANDBOX_INSTANCE_LABEL_KEY` (Tasks 3 & 6).
- Produces:
  - `DEFAULT_MAX_CONCURRENT_SANDBOXES: int = 2`
  - `DockerSandboxRunner.reap_orphans(self) -> ReapReport(containers_removed: int, run_dirs_removed: int, docker_available: bool)` — queries `docker ps -aq --filter label=faren.sandbox=1 --filter label=faren.sandbox.instance=<instance_id>`, runs `docker rm -f` on returned IDs only, and deletes stale `run_dir` folders under `config.run_base_dir` not matching currently active runs. Never raises when Docker daemon is unreachable (`docker_available=False`).
  - `DockerSandboxRunner.close(self) -> None` (async) — runs `docker rm -f` for every container currently tracked in `self._active_containers` and cleans up their `run_dir`s.

- [ ] **Step 1: Write failing L1 tests for concurrency cap, queued timeout safety, instance-scoped reaping, stale `run_dir` sweep, and shutdown cleanup**
  - Add to `backend/tests/test_sandbox_docker_unit.py`:
    - `test_docker_runner_semaphore_limits_concurrent_runs_to_two_and_starts_timeout_after_acquire`: 3 concurrent `run(timeout_s=0.15)` calls where each fake run takes `0.10s` -> max simultaneous in-flight invocations `== 2`, staging occurs inside semaphore, AND the queued 3rd run still succeeds (`status="ok"`) instead of timing out while waiting in queue (`A-R4`!).
    - `test_docker_runner_reap_orphans_is_scoped_by_instance_label_sweeps_stale_dirs_and_respects_cli_timeout`: verifies `docker ps` receives `--filter label=faren.sandbox=1 --filter label=faren.sandbox.instance=<id>`, removes returned orphan IDs and stale `run_base_dir/faren-sb-*` dirs, leaves a second instance's label untouched, and returns `docker_available=False` cleanly within `cli_timeout_s` when daemon is down or hangs (`A-R3`).
    - `test_docker_runner_close_force_removes_active_containers`: invokes `close()` while a container is active and verifies `docker rm -f <active_name>` is called.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -k "semaphore or reap_orphans or close" -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `reap_orphans`, `close`, and semaphore wrapping in `backend/faren/sandbox/docker_runner.py`**
  Acquire `self._semaphore` BEFORE `prepare_run_dir(...)` and BEFORE starting the `request.timeout_s` execution timer (`A-R4`) so queued runs neither copy snapshot files early nor burn their wall-clock execution budget while waiting. Ensure `finally` releases the semaphore even on timeout/cancel. Track active container names + `run_dir`s in a dict guarded for async safety.

- [ ] **Step 4: Run tests**
  Run: `uv run pytest backend/tests/test_sandbox_docker_unit.py -v -rs && uv run mypy --strict backend`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): add semaphore(2), instance-scoped orphan reaper, and shutdown cleanup"`

---

### Task 8: `DispatchingSandboxRunner`, Orchestrator `sandbox_unavailable` Handling & FastAPI Lifespan Wiring (`A7`, `n1`)

**Files:**
- Create: `backend/faren/sandbox/dispatcher.py`
- Modify: `backend/faren/sandbox/__init__.py`
- Modify: `backend/faren/sources/orchestrator.py`
- Modify: `backend/faren/api/app.py`
- Modify: `backend/tests/conftest.py` (autouse fixture blocking real `docker` binary for non-`@pytest.mark.docker` tests — `A-R3`!)
- Test: `backend/tests/test_sandbox_dispatcher.py`

**Interfaces:**
- Consumes: `BuiltinExtractorRunner`, `DockerSandboxRunner`, `SandboxRunner`, `SandboxConfigurationError`, `SourceRunOrchestrator`, `create_app`.
- Produces:
  - `DispatchingSandboxRunner` in `backend/faren/sandbox/dispatcher.py` implementing `SandboxRunner`: routes `BuiltinExtractorRef -> builtin_runner` and `ExtractorCode -> code_runner` (raising `SandboxConfigurationError` if target runner is missing or mismatched); exposes `async def close(self) -> None`.
  - `SourceRunOrchestrator` handles `sandbox_result.status == "sandbox_unavailable"` without triggering extraction drift (`compute_next_health(..., outcome="fetch_error")`, `RunRow(status="interrupted", error_message="sandbox_unavailable: <sanitized>")`, emits `run.finished(status="interrupted", ...)` without `extract.completed`).
  - `create_app(...)` resolves default sandbox `run_base_dir` strictly under the app's data directory (`resolved_db_path.parent / "sandbox-runs"`, falling back to `<default_data_dir>/sandbox-runs` for `:memory:` — `A-R3`), instantiates app-wide `asyncio.Semaphore(2)`, `DockerSandboxRunner` (honoring `FAREN_DOCKER_BIN` env override so non-Docker tests isolate cleanly!), and `DispatchingSandboxRunner`, runs bounded startup `await docker_runner.reap_orphans()` (logging warning & continuing when Docker is unavailable), and closes runners in lifespan `finally:`. Accepts optional `docker_runner: SandboxRunner | None = None` / `sandbox_runner: SandboxRunner | None = None` for clean test injection without changing OpenAPI!
  - `backend/tests/conftest.py` adds an autouse fixture that sets `FAREN_DOCKER_BIN=/nonexistent/faren-docker-disabled-in-non-docker-tests` for every test WITHOUT `@pytest.mark.docker`, ensuring all L1/L4 tests never touch the host Docker daemon (`A-R3`).

- [ ] **Step 1: Write failing tests for dispatcher routing, orchestrator `sandbox_unavailable` no-drift behavior, and FastAPI startup without Docker**
  - Create `backend/tests/test_sandbox_dispatcher.py`:
    - `test_dispatcher_routes_by_extractor_kind_and_rejects_missing_runner`: `BuiltinExtractorRef` goes ONLY to builtin runner; `ExtractorCode` goes ONLY to code runner; missing code runner raises `SandboxConfigurationError`.
    - `test_orchestrator_treats_sandbox_unavailable_as_interrupted_without_health_drift`: run a `code` source with a runner returning `SandboxRunResult(status="sandbox_unavailable", exit_code=-1, duration_s=0.01, stderr_tail="Cannot connect to Docker daemon")`; assert `RunResult.status == "interrupted"`, `"sandbox_unavailable"` in `RunResult.error_message`, source remains `health_state="healthy"`, `consecutive_suspect_runs == 0`, zero `incident` change events, zero `health.changed` SSE events, and `run.finished(status="interrupted")` emitted.
    - `test_app_starts_and_runs_builtin_source_when_docker_unavailable`: launch `create_app` with `docker_bin="/nonexistent/docker-missing"`; verify `/api/health` returns `200`, startup succeeds without raising, `run_base_dir` lives under `tmp_path` (not shared global dir), a `builtin` source executes cleanly, and a `code` source finishes with `status="interrupted"` + `"sandbox_unavailable"` while staying `healthy`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest backend/tests/test_sandbox_dispatcher.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `DispatchingSandboxRunner`, orchestrator branch, exports, `app.py` lifespan wiring, and `conftest.py` non-docker isolation**
  Ensure ZERO changes to `frontend/openapi.json` or any API DTOs! Verify `export_openapi` produces zero git diff.

- [ ] **Step 4: Run tests and verify zero OpenAPI drift**
  Run: `uv run pytest backend/tests/test_sandbox_dispatcher.py backend/tests/test_source_orchestrator.py backend/tests/test_api_sources.py -v -rs && uv run python -m faren.api.export_openapi /tmp/m2a_openapi.json && diff -u frontend/openapi.json /tmp/m2a_openapi.json`
  Expected: PASS, empty diff. (`a1`: `test_source_orchestrator.py`!)

- [ ] **Step 5: Commit**
  `git commit -m "feat(sandbox): add DispatchingSandboxRunner, sandbox_unavailable no-drift path, and lifespan wiring"`

---

### Task 9: Join `DockerSandboxRunner` to Shared 3-Runner Contract Suite & Scope AST Security Scan (`A1`, `R2`, Fable Note #1)

**Files:**
- Create: `backend/tests/fixtures/shared_contract_extractor.py` (single real Python file defining `def extract(reader, log):` for parity testing across ALL 3 runners!)
- Modify: `backend/tests/test_sandbox_contract.py`

**Interfaces:**
- Consumes: `BuiltinExtractorRunner`, `LocalTestRunner`, `DockerSandboxRunner` (Tasks 1–8).
- Produces:
  - `@pytest.mark.docker` parametrized 3-runner contract test running the exact shared contract cases (happy path, raising extractor, stderr truncation, internal `TimeoutError`, path traversal, malformed/non-JSON/non-finite/huge-int output, `max_output_bytes` boundary, `max_records` boundary, wall-clock timeout, snapshot immutability) against `DockerSandboxRunner` alongside existing L1 `builtin` and `local_test` runners.
  - `@pytest.mark.docker` single-file 3-runner parity test (`test_identical_extractor_file_matches_across_builtin_local_and_docker`) importing `extract` from `backend/tests/fixtures/shared_contract_extractor.py` for `BuiltinExtractorRunner` & `LocalTestRunner` and passing its raw `.read_text()` source to `DockerSandboxRunner`, asserting identical `status`, `records`, and `logs` (`a7`: do NOT compare raw `stderr_tail` strings across host vs container paths!).
  - Updated host AST scan (`test_host_production_code_forbids_dynamic_exec_importlib_and_image_import`) scanning ALL `.py` files under `backend/faren/` (excluding `faren/testing/` and `faren/sandbox/image/`): asserts ZERO `exec`/`eval`/`compile`/`__import__`/`importlib` AND ZERO imports of `faren.sandbox.image` or `harness` anywhere in host production code.

- [ ] **Step 1: Add the 3-runner parity fixture, `@pytest.mark.docker` contract test, and tightened host-wide AST test**
  Verify existing L1 tests (`-m "not docker and not llm_live"`) still run with `0 skipped` and new `@pytest.mark.docker` tests run against the real built `faren-sandbox:latest` image.

- [ ] **Step 2: Run both L1 and `@pytest.mark.docker` contract tests**
  Run: `uv run pytest backend/tests/test_sandbox_contract.py -v -rs`
  Expected: ALL PASS (`0 skipped`). Fix any subtle parity mismatch between `harness.py` and `BuiltinExtractorRunner` (e.g., `fetched_at` type, log format, error status mapping) until all 3 runners match identically!

- [ ] **Step 3: Commit**
  `git commit -m "test(sandbox): extend shared contract suite to DockerSandboxRunner with single-file 3-runner parity"`

---

### Task 10: Full L3 Real-Docker Negative Security Suite (`backend/tests/l3_docker/`, `0 skipped`)

**Files:**
- Create: `backend/tests/l3_docker/__init__.py`
- Create: `backend/tests/l3_docker/fixtures/sample_table.pdf` (tiny deterministic multi-row bordered-table PDF generated via pure Python PDF writer, zero GPL deps)
- Create: `backend/tests/l3_docker/test_docker_sandbox_l3.py`

**Interfaces:**
- Consumes: `DockerSandboxRunner`, `DockerSandboxConfig`, `build_sandbox_image` (Tasks 2–8).
- Produces: Comprehensive real-Docker `@pytest.mark.docker` test suite (ZERO mocking!) covering every Opus C #1–#10 and `ADR-001` §5 criterion:
  1. `test_l3_docker_inspect_live_container_matches_adr001_flags`: during a 1.5s container run, calls real `docker inspect` and verifies `HostConfig.NetworkMode == "none"`, `CapDrop == ["ALL"]`, `ReadonlyRootfs is True`, `Config.User == "10001:10001"`, `Memory == 536870912`, `MemorySwap == 536870912`, `PidsLimit == 64`, `Ulimits` includes `fsize` `10485760`, `LogConfig.Type == "none"`, `"no-new-privileges"` in `SecurityOpt`, `/tmp` tmpfs includes `noexec` & `nosuid`, zero `docker.sock` mount.
  2. `test_l3_neg_sec_1_network_dns_and_host_loopback_blocked`: external TCP, DNS lookup, AND a real local TCP listener started on host `127.0.0.1` all fail inside the container.
  3. `test_l3_neg_sec_2_rootfs_out_sibling_and_tmp_noexec_blocked`: writing `/etc/pwn`, `/opt/faren/pwn`, `/out/evil.json`, `/in/evil.txt`, and executing `/tmp/run.sh` all fail with `PermissionError`/`OSError`.
  4. `test_l3_neg_sec_3_host_env_canary_and_secrets_unreadable`: sets unique `FAREN_HOST_CANARY_SECRET` in host env + creates temp secret file; asserts container sees UID `10001`, zero canary env var, and cannot read host secret path or `/etc/shadow`.
  5. `test_l3_neg_sec_4_fork_bomb_blocked_at_64_pids`: spawning >64 subprocesses fails cleanly (`BlockingIOError`/`OSError`) without destabilizing host.
  6. `test_l3_neg_sec_5_oom_1gib_and_704mib_swap_regression`: BOTH `1 GiB` allocation AND `704 MiB` touched allocation (`--memory-swap=512m` regression!) return `status="oom_killed"`, `oom_killed=True`, `records=[]`.
  7. `test_l3_neg_sec_6_infinite_loop_timeout_distinguished_from_oom`: `while True: pass` with `timeout_s=2.0` finishes in `<= 4.5s` with `status="timeout"`, `oom_killed=False`, `exit_code=137`.
  8. `test_l3_child_process_oom_with_parent_exit_zero_reported_as_oom_killed`: extractor spawns child process that allocates `704 MiB` (OOM-killed by cgroup v2), catches child exit, and returns `[{"fake": "ok"}]` with parent exit `0` -> runner MUST report `status="oom_killed"`, `oom_killed=True`, `records=[]` (Review Focus #1!).
  9. `test_l3_rlimit_fsize_bypass_and_stdout_flood_defense`: (a) extractor opens `/out/output.json` directly and writes `25 MiB` -> kernel aborts at `<= 10_485_760` bytes (`Errno 27`); (b) extractor writes `20 MiB` to `sys.stdout` + `sys.stderr` -> runner finishes cleanly with bounded `stderr_tail` (`<= max_stderr_tail_chars`) and zero Docker JSON log file growth (`LogConfig=none`).
  10. `test_l3_sandboxed_pdfplumber_table_extraction`: reads `sample_table.pdf` via `reader.read_bytes(...)` inside `--network=none` container with `pdfplumber` and returns all 6 expected structured rows.
  11. `test_l3_semaphore_caps_concurrent_containers_at_two`: 3 concurrent `1.5s` runs with shared `asyncio.Semaphore(2)` never exceed 2 simultaneous containers matching the test instance label, and total duration reflects queueing (`>= 2.8s`).
  12. `test_l3_60_runs_zero_orphans_and_sigkill_reaper_recovery`: executes 60 short runs (including happy-path, extractor errors, timeouts, and OOMs) and asserts `docker ps -a --filter label=faren.sandbox.instance=<id>` is empty and `run_base_dir` is empty; then spawns a detached sleeping container tagged with the test instance label + fake stale `run_dir`, runs `await runner.reap_orphans()`, and asserts both orphan container and stale `run_dir` are removed while a second sentinel container with a DIFFERENT instance label survives untouched!
  13. `test_l3_image_digest_pinning_rejects_mismatch`: setting `expected_image_id="sha256:" + "0"*64` returns `status="sandbox_unavailable"` without running any container.

- [ ] **Step 1: Generate deterministic `sample_table.pdf` and write `backend/tests/l3_docker/test_docker_sandbox_l3.py`**

- [ ] **Step 2: Run the entire real-Docker L3 suite with `-v -rs`**
  Run: `uv run pytest -m docker -v -rs`
  Expected: ALL tests PASS, **0 skipped**.

- [ ] **Step 3: Commit**
  `git commit -m "test(sandbox): add real-Docker L3 negative security, OOM, PDF, semaphore, and reaper suite"`

---

### Task 11: Mandatory GitHub Actions `l3-docker` CI Job (`A2`)

**Files:**
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Consumes: `uv run faren sandbox build` (Task 2), `uv run pytest -m docker -v -rs` (Tasks 9–10).
- Produces: Dedicated `l3-docker` job in `.github/workflows/ci.yml` on `ubuntu-latest` that checks out the repo, sets up `uv` + Python 3.12, syncs `--frozen --dev`, builds the sandbox image via `uv run faren sandbox build --tag faren-sandbox:latest`, and runs `uv run pytest -m docker -v -rs` (zero-skip gate enforced by `conftest.py`).

- [ ] **Step 1: Add `l3-docker` job to `.github/workflows/ci.yml`**
  Set `timeout-minutes: 15` (`a8`), use Docker Buildx/local cache if helpful, ensure `uv run faren sandbox build --tag faren-sandbox:latest` runs cleanly on `ubuntu-latest`, and run `uv run pytest -m docker -v -rs` so every executed L3 test is listed visibly in CI logs. Also verify `pytest -m "not docker and not llm_live" -rs` passes cleanly with `FAREN_DOCKER_BIN=/nonexistent/docker` (same result with or without Docker installed — `A-R3`).

- [ ] **Step 2: Run full local verification suite (matching all 4 CI jobs)**
  Run:
  ```bash
  uv sync --frozen --dev
  uv run ruff check .
  uv run ruff format --check .
  uv run mypy --strict backend
  uv run pytest -m fixture -v -rs
  uv run pytest -m "not docker and not llm_live" -rs
  uv run pytest -m docker -v -rs
  uv run python -m faren.api.export_openapi /tmp/m2a_ci_openapi.json && diff -u frontend/openapi.json /tmp/m2a_ci_openapi.json
  ```
  Expected: ALL PASS with **0 skipped** and **0 OpenAPI diff**.

- [ ] **Step 3: Commit**
  `git commit -m "ci: add mandatory l3-docker real-Docker security test job"`
