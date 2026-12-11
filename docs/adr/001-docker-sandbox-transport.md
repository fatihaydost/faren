# ADR-001: Hardened Docker Sandbox & Host-Sandbox Transport

- **Status:** Accepted (Spike 1 Verified + Fable 5.2 `APPROVE` with R1–R3 hardening & M4 provisional notes)
- **Date:** 2026-12-09
- **Decision Scope:** Pre-M0 Spike 1 (`docs/spec/architecture.md` §3.2, §3.3, §6)
- **Spike Branch:** `spike/01-docker-sandbox` (`../faren-spike-1/spike/`)
- **Verification Environment:** Linux (Arch, cgroup v2 / systemd driver), Docker `29.10.1`, 6-core / 12-thread x86_64 laptop CPU, `15.35 GiB` RAM (`15,721 MiB`), `15.35 GiB` swap, Python `3.14.10` host / `3.12-slim` (Debian Trixie) containers.

---

## 1. Context

Faren executes LLM-authored Python extractors (`SnapshotBundle -> Record[]`) and parses untrusted raw PDFs without granting container code any network access, host secrets, host filesystem write capability, or unbounded host resources.

`architecture.md` §3.2–§3.3 specifies a pure, stateless sandbox boundary (`read_snapshot()`, `emit(records)`, `log(level, message)` — zero `fetch`, `state`, `llm`, or `mcp` tools inside the container) and left one transport decision open for empirical validation in Spike 1:

- **Option A (File I/O):** Read-only bind-mounted input snapshot bundle (`/in:ro`) + size-bounded writable output files validated by host Pydantic v2.
- **Option B (Unix-Domain Socket Broker):** Per-run `AF_UNIX` socket mounted into the hardened container serving an HTTP/1.1 + JSON broker on the host (`POST /emit`, `POST /log`) with oversized/malformed rejection and slow-client isolation.

Spike 1 built and benchmarked both options side by side against **real Docker** (zero mocking), validated all six negative security tests, proved sandboxed `pdfplumber` table extraction, verified the 2-sandbox concurrency semaphore, and measured peak RAM under 2 sandboxes + 1 bare Playwright/Chromium container.

---

## 2. Decision

1. **Adopt Option A (Hardened Single-File I/O)** as the default transport for `DockerSandboxRunner` in M2.
2. **Lock the Mandatory Hardened Docker Flag Set** (including empirically discovered `--memory-swap=512m` and `--ulimit fsize=...`, Fable review R1–R3 additions `--log-driver=none` + bounded host pipe read, dedicated non-colliding container UID `10001:10001`, unconditional `OOMKilled` inspection even on exit `0`, host JSON parsing hardening, and omitting `--rm` in favor of post-exit `docker inspect` + `finally: docker rm -f`).
3. **Mark Chromium (`faren-browser`) sandbox findings in §6 as Provisional (confirm in M4)**, adding Playwright custom seccomp probe before `--no-sandbox`, gateway-IP TCP negative test, tokenized internal control channel, and restricting v1 authenticated sources to Tier 1 HTTP.

---

## 3. Minimal Hardened Sandbox Image (`faren-sandbox:spike`)

Built from `python:3.12-slim` (Debian Trixie), total image size **`295 MB`**, running as non-root UID `1000` / GID `1000` (`agent`, `/usr/sbin/nologin`, `HOME=/tmp`, `PYTHONDONTWRITEBYTECODE=1`).

### License Audit (Zero AGPL Verified Inside Image)

Every installed Python distribution inside `faren-sandbox:spike` was inspected via `importlib.metadata`:

| Package | Version | License |
|---|---|---|
| `beautifulsoup4` | 4.13.4 | MIT |
| `lxml` | 5.3.2 | BSD-3-Clause |
| `pdfplumber` | 0.11.6 | MIT |
| `pdfminer.six` | 20250327 | MIT |
| `pypdfium2` | 5.15.2 | Apache-2.0 / BSD-3-Clause |
| `Pillow` | 13.0.0 | MIT-CMU |
| `pydantic` / `pydantic-core` | 2.11.3 / 2.33.1 | MIT |
| `cryptography` | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| `cffi` / `pycparser` | 2.1.1 / 3.12 | MIT-0 / BSD-3-Clause |
| `soupsieve`, `charset-normalizer`, `annotated-types`, `typing-inspection`, `typing-extensions` | latest pinned | MIT / PSF-2.0 |

### Mandatory Runtime Flags (Single Source of Truth)

Every sandbox invocation MUST enforce:

```text
docker run
  --name faren-sb-<run_id>
  --label faren.sandbox=1
  --log-driver=none
  --network=none
  --cap-drop=ALL
  --security-opt=no-new-privileges
  --read-only
  --tmpfs /tmp:rw,noexec,nosuid,size=64m
  --user 10001:10001
  --memory=512m
  --memory-swap=512m
  --cpus=1
  --pids-limit=64
  --ulimit fsize=10485760:10485760
  -v <run_dir>/in:/in:ro
  -v <run_dir>/output.json:/out/output.json:rw
  -v <run_dir>/logs.jsonl:/out/logs.jsonl:rw
```

*(Note: Spike 1 measured the runtime flags with UID `1000:1000` and default log driver; Fable 5.2 review R1–R3 tightened the production M2 contract to `--user 10001:10001` [non-colliding UID], `--log-driver=none` [eliminates unbounded `json-file` host disk writes since `RLIMIT_FSIZE` does not cap pipes] + host-side bounded stdout/stderr pipe reader [e.g., 64 KiB cap], and unconditional `OOMKilled` check even on `exit_code == 0`.)*

**Three Critical Hardening Details Proven in Spike 1:**

1. **`--memory-swap=512m` is mandatory on swap-enabled Linux hosts:**
   - Without `--memory-swap=512m`, Docker defaults `memory+swap` to `2 × --memory = 1024 MiB`.
   - Empirically tested with a `704 MiB` touched allocation: **without** `--memory-swap=512m`, the container **survived (`exit_code=0`, `oom_killed=False`)** by spilling ~200 MiB into host swap. **With** `--memory-swap=512m`, the same `704 MiB` allocation was killed deterministically (`exit_code=137`, `State.OOMKilled=true`) in `0.581s`.
2. **Pre-created single-file mount targets inside `--read-only` rootfs + `--ulimit fsize`:**
   - The image pre-creates `/out` (`0555`, root-owned) with empty placeholder files `/out/output.json` and `/out/logs.jsonl`.
   - At runtime, only those two pre-created files are bind-mounted `:rw`. Because `/out` itself lives on the `--read-only` rootfs, untrusted code **cannot** create sibling files in `/out` (`Errno 30: Read-only file system`).
   - Kernel `RLIMIT_FSIZE` (`--ulimit fsize=10485760:10485760`, 10 MiB) enforces an OS-level write ceiling even if untrusted code bypasses `SandboxSDK` and writes directly to `/out/output.json` (verified: hostile 25 MiB write aborted at exactly `10,485,760` bytes with `Errno 27: File too large`).
   - Host still checks `os.path.getsize() <= max_output_bytes` **before** reading bytes into memory and validates strictly via Pydantic v2.
3. **Omit `--rm` during execution; inspect `State.OOMKilled` unconditionally (even when `exit_code == 0`), then `docker rm -f` in `finally:`:**
   - Both cgroup OOM kills and host `docker kill` timeouts yield `exit_code=137` (`128 + SIGKILL`), and under cgroup v2 a child process can be OOM-killed while the parent process still exits `0`.
   - Passing `--rm` destroys container state before `docker inspect` can read `State.OOMKilled`.
   - Keeping the container until `finally: docker rm -f <name>` and inspecting `State.OOMKilled` on every completed run lets the host distinguish `OOM_KILLED` (`oom_killed=true`) from `TIMEOUT` (`oom_killed=false`) and catch silent child OOMs with `~59 ms` mean cleanup overhead and `0` orphans.
4. **Prevent stdout/stderr host disk exhaustion (R1) & harden host JSON parsing (R3):**
   - `RLIMIT_FSIZE` caps regular files only, not stdout/stderr pipes; passing `--log-driver=none` (or `--log-driver=local --log-opt max-size=1m --log-opt max-file=1`) plus capping host pipe reads to `64 KiB` stops stdout-flood attacks.
   - Before Pydantic validation, the host enforces a max record count (e.g., `10_000`), catches `RecursionError` / deeply nested JSON / huge integer conversion (`sys.set_int_max_str_digits`) and maps all parse failures cleanly to `RunStatus.VALIDATION_ERROR`.

---

## 4. Transport Comparison: Option A (File I/O) vs Option B (UDS Broker)

Both transports were implemented in full (`spike/host/transport_file.py` vs `spike/host/transport_uds.py`) and benchmarked across **20 interleaved runs each** (`A, B, B, A, ...` to eliminate host thermal/load order bias) on a deterministic `2.03 MiB` (`2,128,657` bytes) HTML snapshot emitting `200` Pydantic-validated records.

### Quantitative Comparison

| Criterion | Option A — Hardened File I/O | Option B — Per-Run UDS HTTP/JSON Broker |
|---|---|---|
| **Latency `min` (20 runs, 2.03 MiB HTML)** | `0.668 s` | `0.665 s` |
| **Latency `p50` (target `<= 2.0 s`)** | **`0.761 s`** (PASS) | **`0.756 s`** (PASS) |
| **Latency `mean`** | `1.301 s` | `1.225 s` |
| **Latency `p95` (target `<= 4.0 s`)** | **`2.790 s`** (PASS) | **`2.451 s`** (PASS) |
| **Latency `max`** | `3.374 s` | `2.890 s` |
| **Cleanup mean (`docker rm -f` + rmtree)** | `0.059 s` | `0.060 s` |
| **Happy-path failures (20 runs)** | `0 / 20` | `0 / 20` |
| **PDF table extraction (`pdfplumber`, 12 rows)** | `0.641 s` (`12/12` rows) | `0.555 s` (`12/12` rows) |
| **6 Negative security tests** | **6 / 6 PASS** | **6 / 6 PASS** |
| **Oversized output defense** | Kernel `RLIMIT_FSIZE` (`Errno 27` at 10 MiB) + host `stat()` pre-read cap | Broker `413 Payload Too Large` on header/stream cap (`10 MiB`) |
| **Malformed JSON / Schema defense** | Host Pydantic `ValidationError` -> `VALIDATION_ERROR` | Inline HTTP `400` (bad JSON) / `422` (bad schema) |
| **Slow-client / Slowloris exposure** | **Not applicable (zero host listener)** | Requires per-conn task isolation, header/body timeouts (`408`), conn cap (`503`); verified fast run `0.699 s` unblocked while slow client timed out `408` |
| **Host transport complexity (LOC)** | **`277 LOC`** (zero socket server / HTTP parser) | **`506 LOC`** (`1.83×` larger; custom HTTP/1.1 parser & lifecycle) |
| **Host writable filesystem surface** | 2 pre-created files only (`RLIMIT_FSIZE`-capped, RO parent dir) | 0 writable data files (1 bind-mounted socket inode) |
| **Cross-platform Docker portability** | Native Linux, WSL2, Docker Desktop macOS/Windows | Native Linux only (`AF_UNIX` bind-mount breaks across Docker Desktop VM boundary; Linux `108`-byte `sun_path` limit) |

### Why Option A Wins Decisively

1. **Zero host-side socket/HTTP attack surface:** Option B runs a network protocol parser (`asyncio.start_unix_server` + HTTP/1.1 framing) inside the privileged host process directly exposed to untrusted LLM-generated code. Option A eliminates slowloris, connection-flood, header-smuggling, and socket-lifecycle bug classes altogether.
2. **Simplicity matches the pure contract (§3.2):** Faren intentionally keeps `fetch`, `state`, `llm`, and `mcp` on the host. Extractors are strictly one-way batch functions (`SnapshotBundle -> Record[]`) completing in `~0.76s` (`p50`). Option B's only architectural advantage — bidirectional mid-run RPC — is explicitly forbidden by Faren's security model.
3. **Statistically equivalent latency:** Both transports share the exact same ~`0.76s` `p50` (5 ms delta — container creation + `lxml` parsing account for >99% of wall time). Occasional `1.5–2.8s` runs appeared synchronously in both interleaved tracks due to host/cgroup-v2 jitter while staying comfortably inside the `4.0s` `p95` budget.
4. **Defense-in-depth disk cap without a broker:** Single-file mounts onto a `--read-only` `/out` directory + `--ulimit fsize` provide hard kernel enforcement against disk exhaustion with 45% less code than Option B.
5. **Reversibility:** `DockerSandboxRunner` implements the `SandboxRunner` ABC. Because Spike 1 already proved Option B works under `--network=none --cap-drop=ALL --read-only --user 1000:1000`, switching to Option B in a future post-v1 phase remains a localized implementation swap if bidirectional sandbox RPC is ever introduced.

---

## 5. Mandatory Verification Matrix (Real Docker — Zero Mocking)

All checks executed via `python3 spike/run_spike.py` (raw evidence saved in `spike/spike1_results.json`):

| # | Mandatory Check | Target / Pass Criterion | Observed Empirical Result | Verdict |
|---|---|---|---|---|
| 1 | Minimal sandbox image (`faren-sandbox:spike`) | `python:3.12-slim` + `bs4`, `lxml`, `pdfplumber`, `pydantic`, UID `1000`, zero AGPL | `295 MB`, `uid=1000 gid=1000`, 100% MIT/BSD/Apache-2.0/PSF-2.0 | **PASS** |
| 2 | Happy-path latency — Option A (20 runs, `2.03 MiB` HTML, `200` records) | `p50 <= 2.0s`, `p95 <= 4.0s`, `0` failures | `p50 = 0.761s`, `p95 = 2.790s`, `min = 0.668s`, `max = 3.374s`, `0/20` failures | **PASS** |
| 3 | Happy-path latency — Option B (20 runs, `2.03 MiB` HTML, `200` records) | `p50 <= 2.0s`, `p95 <= 4.0s`, `0` failures | `p50 = 0.756s`, `p95 = 2.451s`, `min = 0.665s`, `max = 2.890s`, `0/20` failures | **PASS** |
| 4 | Transport abuse — Option A (`RLIMIT_FSIZE` + malformed Pydantic) | Hostile 25 MiB bypass capped <= 10 MiB; bad schema rejected | Stopped at `10,485,760` bytes (`Errno 27 File too large`); bad schema -> `VALIDATION_ERROR` | **PASS** |
| 5 | Transport abuse — Option B (`413`/`400`/`422` + slow-client isolation) | Oversized `413`, bad JSON `400`, bad schema `422`; stalled client does not block concurrent run | `413`/`400`/`422` returned; fast run finished in `0.699s` (`200` records) while stalled client got `408` + timeout kill | **PASS** |
| 6 | **Neg-Sec 1:** Outbound TCP + DNS + host localhost (`127.0.0.1:8080`) | All fail inside sandbox (tested on A & B) | DNS `gaierror (-3)`, external TCP `Errno 101 Network is unreachable`, localhost `Errno 111 Connection refused` (both A & B) | **PASS** |
| 7 | **Neg-Sec 2:** Rootfs write (`/etc`, `/app`, `/`, `/out/evil`, `/tmp` exec) | All fail inside sandbox (tested on A & B) | `/etc`, `/app`, `/`, `/out/evil` -> `Errno 30 Read-only file system`; `/tmp/test_exec.sh` -> `Errno 13 Permission denied` (`noexec`) | **PASS** |
| 8 | **Neg-Sec 3:** Host env canary + host secret file (`~/.config/faren/.env`) | Host canary absent; secret path unreadable; UID `1000` (A & B) | `suspicious_env_keys=[]`, `uid=1000`, `~/.config/faren/.env` -> `FileNotFoundError`, `/etc/shadow` -> `PermissionError` | **PASS** |
| 9 | **Neg-Sec 4:** Fork > 64 processes (`--pids-limit=64`) | Fork fails before exceeding 64 PIDs (A & B) | Blocked after `63` child processes (+1 parent = `64`) with `BlockingIOError (Errno 11)` | **PASS** |
| 10 | **Neg-Sec 5:** Allocate `1 GiB` RAM (`--memory=512m --memory-swap=512m`) | Distinguishable OOM kill (`exit 137`, `OOMKilled=true`) (A & B) | A: `oom_killed=True`, `rc=137` (`0.593s`); B: `oom_killed=True`, `rc=137` (`0.597s`). *(Diagnostic: `704 MiB` survived without `--memory-swap=512m`, killed with it.)* | **PASS** |
| 11 | **Neg-Sec 6:** CPU infinite loop with `timeout = 2.0s` | Host kills container within `timeout + 2s` (`<= 4.0s`), `OOMKilled=false` | A: `status=timeout`, `rc=137`, `oom_killed=False` in `2.065s`; B: `2.062s` | **PASS** |
| 12 | Zero-orphan cleanup (60+ runs incl. OOM/timeout/slowloris) | `0` spike containers in `docker ps -a`; `0` leftover temp dirs/sockets | `spike_containers_remaining=[]`, `tmp_paths_remaining=[]`, host container ID set identical (`8` before / `8` after) | **PASS** |
| 13 | Sandboxed PDF proof (`pdfplumber` MIT inside `--network=none`) | Extract multi-row table PDF into validated Pydantic records | `12/12` bordered table rows extracted (`pdf-001`..`pdf-012`), `0` stderr warnings; A: `0.641s`, B: `0.555s` | **PASS** |
| 14 | Concurrency semaphore (`limit = 2`, `3` concurrent 1.8s runs) | Max simultaneous containers `<= 2`; 3rd waits for 1st completion | `max_concurrent_observed=2`; 1st ended at `t=2.265s`, 3rd started at `t=2.298s` (`total=4.530s`) | **PASS** |
| 15 | Peak RAM load (`2` sandboxes + `1` bare Playwright/Chromium container) | Host `MemAvailable >= 1024 MiB` (`1 GiB`) during concurrent overlap | Baseline `7,143.45 MiB` -> min during 42 overlap samples **`6,773.77 MiB`** (`drop = 369.68 MiB`). `docker stats`: Chromium `178.5 MiB / 1 GiB` (`86` PIDs), Sandbox 1 `22.87 MiB`, Sandbox 2 `22.87 MiB` | **PASS** |

---

## 6. Chromium (`faren-browser`) Findings & M4 Compensations *(Provisional — Confirm in M4)*

> **Provisional Note (Fable 5.2 Review):** Spike 1 ran a bare Chromium RAM probe only; full browser isolation, seccomp, and egress testing will be executed and locked in **M4** before Tier 3 ships.

### Empirical Probe Result (`faren-browser:spike`, Playwright `1.65.3` / Chrome Headless Shell `159`)

Launching Playwright Chromium with Chromium's internal sandbox enabled (`chromium_sandbox=True`) **failed under both** hardened (`--cap-drop=ALL --security-opt=no-new-privileges --user 1000:1000`) and default Docker non-root profiles:

```text
BrowserType.launch: Target page, context or browser has been closed
Browser logs: Chromium sandboxing failed!
```

Root cause: Docker's default seccomp profile blocks unprivileged `clone(CLONE_NEWUSER)` user namespaces inside containers, and non-root UID 1000 cannot use a setuid sandbox helper. Launching with `chromium_sandbox=False` (`--no-sandbox`) + `--disable-gpu --disable-dev-shm-usage` succeeded cleanly under full container hardening (`--cap-drop=ALL --security-opt=no-new-privileges --read-only --user 1000:1000`), rendering all `300` JS-generated DOM nodes.

### Mandatory Compensating Controls & M4 Validation Gates

Before accepting `--no-sandbox` in M4, run a **30-minute probe with Playwright's custom seccomp profile** (allowing `clone(CLONE_NEWUSER)` safely inside the container) to see if Chromium's internal sandbox can remain enabled without `--privileged`. If `--no-sandbox` remains necessary, **the Docker container + network isolation becomes the primary security boundary**, and M4 MUST enforce all controls below:

1. **Dedicated isolated container (`faren-browser`):** Strictly separate from the host backend and from `faren-sandbox` extractor containers. Never mount `docker.sock`, host home directories, or `~/.config/faren/` secrets.
2. **Container-level kernel hardening:** `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--read-only` rootfs, `--user 10001:10001`, `--log-driver=none`, bounded `--tmpfs /tmp:rw,nosuid,size=128m`, `--shm-size=256m` (with `--disable-dev-shm-usage`), `--memory=1g --memory-swap=1g`, `--cpus=1`.
3. **Explicit `--pids-limit=256` (not `64`):** Live `docker stats` showed a single headless Chromium container rendering one page spawns **`86` PIDs/threads**. Setting `--pids-limit=64` would crash Chromium; `256` accommodates browser subprocesses while still blocking fork bombs.
4. **Zero direct egress — `--internal` Docker network + host SSRF egress proxy + gateway negative test:** Attach `faren-browser` exclusively to a Docker `--internal` bridge and route 100% of Chromium egress through a host-side SSRF-validating proxy. **Mandatory M4 negative test:** because Docker `--internal` networks may still allow `INPUT` to host services bound on `0.0.0.0` via the bridge gateway IP, M4 must verify direct TCP from inside `faren-browser` to the gateway IP on host ports is blocked.
5. **Tokenized in-container control channel:** Because Chromium exempts `127.0.0.1` loopback from `--proxy-server`, any control server listening inside `faren-browser` MUST require a per-boot random bearer token (preventing SSRF from rendered pages hitting the container's own control port).
6. **Authenticated sources restricted to Tier 1 HTTP in v1:** Because an HTTPS `CONNECT` tunnel prevents the host proxy from injecting secret headers/cookies into encrypted requests without putting secrets inside the browser container, **v1 restricts secret header/cookie authenticated sources strictly to Tier 1 HTTP** (secrets never enter `faren-browser`).
7. **Ephemeral state & concurrency = 1:** Use a fresh `BrowserContext` per fetch (blocking images/fonts/media), enforce global host browser semaphore `= 1`, and auto-recycle Chromium every `N` pages (e.g., `25` pages or on crash).
8. **Debian Trixie packaging note (`python:3.12-slim`):** Install `libatomic1` via `apt-get` before running `playwright install chromium --with-deps`, and pin Playwright `>= 1.65`.

### Host RAM Headroom Math

- Observed concurrent drop (1 active Chromium + 2 sandboxes holding parsed `2.03 MiB` HTML trees): **`369.68 MiB`** (per-container RSS sum: `178.5 + 22.9 + 22.9 = 224.3 MiB` plus OS page/containerd overhead).
- Even at the conservative `4,096 MiB` free RAM floor documented in `architecture.md §1.2`:
  - Typical concurrent load leaves `~3,726 MiB` `MemAvailable` (`3.6×` above the `1 GiB` floor).
  - Absolute cgroup worst-case (`1 GiB` browser + `2 × 512 MiB` sandboxes = `2 GiB` ceiling) still leaves `~2,048 MiB` `MemAvailable` (`2×` above the `1 GiB` floor).

---

## 7. Concrete Recommendations for M0 and M2

### For M0 (Walking Skeleton & Core Contracts)
- Define the `SandboxRunner` ABC in `backend/faren/sandbox/base.py` using the exact pure contract proven here:
  - Input: `SnapshotBundle` (directory path + manifest) + `extractor_code: str` + `timeout_s: float` + `max_output_bytes: int` (default `10 MiB`).
  - Output: `SandboxRunResult` with explicit `RunStatus` enum (`ok`, `timeout`, `oom_killed`, `extractor_error`, `validation_error`, `oversized_output`, `transport_error`), `records`, `logs`, `exit_code`, `oom_killed`, `duration_s`, `stderr_tail`.
- Implement `LocalTestRunner` (L1 unit tests only) matching the exact same `SandboxSDK` surface (`read_snapshot`, `emit`, `log`) and Pydantic validation path.

### For M2 (`DockerSandboxRunner` & L3 Real-Docker Gate)
- Implement `DockerSandboxRunner` in `backend/faren/sandbox/docker_runner.py` using **Option A** with the exact locked flag set (`--log-driver=none`, `--network=none`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`, `--user 10001:10001`, `--memory=512m --memory-swap=512m`, `--cpus=1`, `--pids-limit=64`, `--ulimit fsize=10485760:10485760`, single-file mounts `/out/output.json` & `/out/logs.jsonl` on RO `/out`, `/in:ro`) + bounded host stdout/stderr pipe read (`64 KiB`) + unconditional `State.OOMKilled` inspect on every run (including `exit_code == 0`).
- **Host UID portability (R2 — zero UID branching):** Always use container UID/GID `10001:10001` (avoids colliding with host UID `1000` or CI UID `1001`). Create per-run `run_dir` at mode `0700` owned by host user, set `run_dir/in` to `0755` (files `0644`), and set the two pre-created output files (`output.json`, `logs.jsonl`) unconditionally to `0666` inside the `0700` `run_dir` so UID `10001` can always read `/in` and write `/out/*` cleanly on both dev laptops and CI runners without exposing files to other host users.
- **Host JSON parsing hardening (R3, L1 unit tests):** Cap max emitted records (default `10_000`), guard against deeply nested JSON (`RecursionError`) and huge integer strings (`sys.set_int_max_str_digits`), mapping all hostile payloads cleanly to `RunStatus.VALIDATION_ERROR`.
- **Global Concurrency Semaphore:** Instantiate one shared `asyncio.Semaphore(2)` in app state for `DockerSandboxRunner` (and `asyncio.Semaphore(1)` in M4 for `faren-browser`).
- **Startup Orphan Reaper:** On FastAPI startup lifespan, run `docker rm -f` for any stale container matching `--filter label=faren.sandbox=1` (recovers cleanly from hard host power loss or `SIGKILL`).
- **L3 Test Suite (`@pytest.mark.docker`, `0 skipped` required for M2 exit):** Port all 6 negative security tests + `RLIMIT_FSIZE` bypass test + **`stdout-flood` negative test (R1)** + `704 MiB` `--memory-swap=512m` regression test + sandboxed `pdfplumber` test + semaphore test + zero-orphan assertion into `backend/tests/l3_docker/`.

---

## 8. Amendment 1 (Pre-M2a Runtime Hardening & ABI Alignment — 2026-12-10)

Added before M2a execution (closing Fable plan review `A-R1`, `A-R2`, `A-R3` and `n2`) without rewriting historical Spike 1 measurements:

1. **Updated Mandatory Runtime Flag Set (supersedes §3 block verbatim for M2a golden tests):**
   ```text
   docker run
     --pull=never
     --name faren-sb-<run_id>
     --label faren.sandbox=1
     --label faren.sandbox.instance=<instance_id>
     --log-driver=none
     --network=none
     --cap-drop=ALL
     --security-opt=no-new-privileges
     --read-only
     --tmpfs /tmp:rw,noexec,nosuid,size=64m
     --user 10001:10001
     --memory=512m
     --memory-swap=512m
     --cpus=1
     --pids-limit=64
     --ulimit fsize=10485760:10485760
     -v <run_dir>/in:/in:ro
     -v <run_dir>/output.json:/out/output.json:rw
     -v <run_dir>/logs.jsonl:/out/logs.jsonl:rw
     <verified_image_id>
   ```
   - `--pull=never` enforces the spec's zero auto-pull invariant at the Docker CLI boundary.
   - `--label faren.sandbox.instance=<sha256(resolved_run_base_dir)[:12]>` scopes orphan reaping strictly to the current Faren data directory / test instance so concurrent L3 tests or separate instances on the same host never kill each other's containers.
   - `<verified_image_id>` MUST be the local immutable `sha256:<64-hex>` Image ID resolved via `docker image inspect --format '{{.Id}}'` (and matched against optional `FAREN_SANDBOX_IMAGE_DIGEST`), never a mutable tag.
2. **State-Based Error Classification & Bounded Helper Timeouts:**
   - Container exit classification MUST inspect `{{json .State}}` (`Status`, `ExitCode`, `OOMKilled`, `Error`) rather than relying blindly on `docker run` CLI exit codes (`125`/`126`/`127`). Missing container, `Status == "created"`, non-empty `State.Error`, or failed inspect classifies as `SandboxStatus = "sandbox_unavailable"` (never extraction drift).
   - Every auxiliary `docker` CLI call (`image inspect`, `inspect`, `ps`, `kill`, `rm -f`) MUST carry a fixed host timeout (default `10s`) so a wedged Docker daemon never hangs app startup, `reap_orphans()`, or `finally` cleanup.
3. **Unified Extractor ABI Pointer (supersedes §7 `read_snapshot/emit` wording):**
   - Per `ADR-002 Amendment 1` and `docs/spec/architecture.md` v1.4 §3.2, all runners (`BuiltinExtractorRunner`, `LocalTestRunner`, `DockerSandboxRunner`) share the single duck-typed `def extract(reader, log) -> list[dict]` entrypoint; the baked-in container harness (`/opt/faren/harness.py`) owns writing `/out/output.json` and `/out/logs.jsonl`.

---

## 9. Amendment 2 (M4b `faren-browser` Isolation, Minimal Seccomp & Dual Unix-Socket Host SSRF Proxy — 2026-12-11)

Supersedes the *provisional* status of §6 based on empirical probes executed on `2026-12-11` (`Docker 29.10.1`, cgroup v2, `kernel.unprivileged_userns_clone=1`, `faren-browser:spike` Playwright / Chromium, `faren-sandbox:latest`; raw evidence in `probe_results.json` and `probe_c3_c5_results.json`).

### 1. Empirical Probe Results

| Probe | Configuration | Result |
|---|---|---|
| **A1** Default Docker seccomp + `chromium_sandbox=True` | `--network=none --cap-drop=ALL --security-opt=no-new-privileges --read-only --user 10001:10001 --pids-limit=256 --memory=1g --memory-swap=1g --cpus=1` | **FAIL** (`Chromium sandboxing failed!` — default Docker seccomp blocks `clone(CLONE_NEWUSER)`) |
| **A2a** Tight custom seccomp (no `setns`/`pivot_root`/`chroot`, `socket()` restricted to `AF_UNIX/AF_INET/AF_INET6`) + `chromium_sandbox=True` | Same hardened flags + `--init` + `--security-opt seccomp=<tight-no-chroot.json>` | **FAIL** (proving Chromium's userns sandbox requires `chroot`) |
| **A2b** Tight custom seccomp (Docker default base + **4 named additions: `clone`, `clone3`, `unshare`, `chroot`**; `setns` & `pivot_root` dropped; `socket()` arg0 restricted strictly to `AF_UNIX=1`, `AF_INET=2`, `AF_INET6=10`) + `chromium_sandbox=True` | Same hardened flags + `--init` + `--security-opt seccomp=<chrome-seccomp.json>` (NO `--privileged`, NO `CAP_SYS_ADMIN`) | **PASS** (`TIGHT_OK` JS evaluation with Chromium's internal user-namespace sandbox **enabled**; negative syscall checks verified `mount`, `ptrace`, `bpf`, `keyctl`, `io_uring_setup`, `userfaultfd`, and `socket(AF_NETLINK)` ALL fail with `EPERM` [`errno=1`]) |
| **A3** Default Docker seccomp + `chromium_sandbox=False` | Same hardened flags **without** custom seccomp (Docker default seccomp applies) | **PASS** (`OK:4` in `0.622s`; retained strictly as explicit opt-in fallback for AppArmor-restricted kernels) |
| **B1** Direct TCP egress from `faren-browser` (`--network=none`) | Direct socket tests to `1.1.1.1:80`, Docker bridge gateway `172.17.0.1:80`, host fixture `127.0.0.1:<spa_port>`, host forbidden `127.0.0.1:<forbidden_port>` | **PASS (100% blocked)**: `1.1.1.1` & `172.17.0.1` fail with `ENETUNREACH` (`errno 101`); host loopback ports fail with `ECONNREFUSED` (`errno 111`) |
| **B2** Unix-socket Host SSRF Egress Proxy + `--proxy-bypass-list=<-loopback>` | Container-local `127.0.0.1:<ephemeral>` asyncio TCP→Unix forwarder to bind-mounted `/run/faren/egress.sock` backed by host `validate_and_resolve_url` + `FetchPolicy`; 3 fresh `BrowserContext` fetches + HTTPS `CONNECT` tunnel | **PASS**: JS SPA rendered (`SPA-1`, `SPA-2`), XHR `/api/items` captured (`200`, JSON body), HTTPS `CONNECT` (`TLS_CONNECT_OK`), steady fetch latency `0.576s`–`0.659s`. SSRF subresources (`169.254.169.254`, `10.0.0.1`, non-allowlisted `127.0.0.1:<forbidden>`) all blocked `403` at host proxy; forbidden server received **`0` requests** |
| **B3** Reversed control channel (`C3`) + `0700` host confinement (ZERO container-writable host directories) | Host creates and listens on BOTH `egress.sock` and `control.sock` (`0666` single-file mounts) plus RO `token` (`0444`) inside a `0700` host dir; container connects OUT to `/run/faren/control.sock` and authenticates with `{"op": "hello", "token": ...}` | **PASS** (`REV_CTRL_OK`, `hello_token_ok=True`, `pong_ok=True`; zero writable host directories, eliminating host symlink-replacement and disk-fill attacks) |
| **C** Sandboxed PDF extraction (`pdfplumber` + `pypdfium2`) | Existing `faren-sandbox:latest` (`--network=none --cap-drop=ALL --read-only --user 10001:10001 --memory=512m --pids-limit=64`) on minimal PDF fixture | **PASS**: both `pdfplumber` and `pypdfium2` extracted exact text in `0.003s` |

### 2. Locked M4b `faren-browser` Architecture (`--network=none` + Reversed Dual Unix Sockets)

Because `--network=none` removes the Docker bridge and gateway IP completely, `faren-browser` **replaces** the provisional §6 `--internal` Docker network design with a strictly stronger zero-network architecture:

1. **Zero IP interfaces (`--network=none`) & Zombie Reaping (`--init`):** No Docker bridge, no gateway IP, no host `0.0.0.0` service reachability, no UDP/53 DNS exfiltration, no iptables/root setup, and no leaked Docker networks on crash. `--init` runs Docker's tiny init process as PID 1 to reap Chromium subprocess zombies.
2. **Host SSRF Egress Proxy over Unix Domain Socket (`/run/faren/egress.sock`):**
   - The host runs `HostSSRFEgressProxy` listening exclusively on `<browser_run_dir>/egress.sock` (`0666` inside `0700` `<browser_run_dir>`, bind-mounted as a single file to `/run/faren/egress.sock`).
   - Inside the container, the baked-in daemon runs a tiny loopback-only (`127.0.0.1:<ephemeral>`) TCP→Unix-socket forwarder and launches Chromium with `--proxy-server=http://127.0.0.1:<ephemeral>` and `--proxy-bypass-list=<-loopback>` (so even `dev_loopback_allow` fixture URLs route through the Host SSRF Proxy).
   - **Mandatory Proxy Enforcement (`C6`):**
     - Every HTTP request and HTTPS `CONNECT` request is validated by Faren's `validate_and_resolve_url` + `FetchPolicy` (DNS-first resolution, all IPs checked against `classify_ip_blocked`, pinned IP connection, `Host` header normalization, smuggling/oversized-header rejection).
     - **Port Policy:** `CONNECT` permits **port `443`** ONLY (plus exact `(ip, port)` pairs in `policy.dev_loopback_allow`); plain HTTP permits **port `80`** ONLY (plus exact `(ip, port)` pairs in `policy.dev_loopback_allow`).
     - **Mandatory Per-Fetch Budgets:** Under `asyncio.Semaphore(1)`, every fetch resets mandatory host-enforced budgets: **`max_requests_per_fetch = 200`** AND **`max_bytes_per_fetch = 30 MiB`** (counting request uploads + HTTP responses + bidirectional `CONNECT` tunnel bytes combined), plus per-request cap (`policy.max_response_bytes = 10 MiB`), per-tunnel cap (`25 MiB`), `max_connections = 64`, and idle/total timeouts (`30s` / `60s`).
     - **Socket Inode Rule:** Because `egress.sock` and `control.sock` are single-file bind mounts, if either host socket is ever recreated/rebound, `BrowserFetcher` MUST stop and recreate the `faren-browser` container so no mount ever references a stale unlinked inode.
3. **Reversed Tokenized Control Channel over Unix Domain Socket (`/run/faren/control.sock`, `C3`):**
   - The host creates and listens on `<browser_run_dir>/control.sock` (`0666` single-file bind mount inside `0700` `<browser_run_dir>`) — leaving **ZERO container-writable directories on the host** (preventing symlink-replacement to host sockets and host disk exhaustion).
   - The container daemon connects OUT to `/run/faren/control.sock` at boot and sends a framed handshake `{"op": "hello", "token": "<token>"}` reading the per-boot 256-bit random token from `/run/faren/token` (RO file mount inside `0700` host parent — never in CLI argv or container env). The host validates the token with `hmac.compare_digest` before sending any fetch command.
   - Because Chromium's HTTP/WS stack cannot connect to Unix sockets, rendered pages cannot reach the control channel even without the token.
   - **Untrusted Control Response Bounds:** The host enforces a strict **`16 MiB` maximum control response frame size** and validates every daemon reply with strict Pydantic v2 (`extra="forbid"`) schemas before decoding or persisting any payload.
4. **Minimal Seccomp Profile, Trade-Off Disclosure & Fallback Policy (`C4`, `C5`, `D1`):**
   - **Default (`browser_sandbox_mode = "sandboxed"`):** Passes `--security-opt seccomp=<bundled chrome-seccomp.json>` and runs Chromium with **`chromium_sandbox=True`**. `chrome-seccomp.json` is derived strictly from Docker's default seccomp allowlist plus **4 empirically required named additions** for Chromium's unprivileged user-namespace sandbox (`clone`, `clone3`, `unshare`, `chroot` — `setns` and `pivot_root` proved unnecessary and excluded), while restricting `socket()` arg0 strictly to `AF_UNIX (1)`, `AF_INET (2)`, and `AF_INET6 (10)` (blocking `AF_NETLINK` and `AF_PACKET` even inside the nested user namespace, neutralizing netfilter attack surface). *Accepted residual trade-off:* unprivileged user namespaces still expose standard Linux userns kernel code; we accept this trade-off specifically to retain Chromium's multi-process renderer sandbox, mitigated by `--network=none`, `--cap-drop=ALL`, `--no-new-privileges`, `--read-only`, UID `10001`, and `AF_NETLINK` denial.
   - **Explicit Opt-In Fallback (`browser_sandbox_mode = "no_sandbox_fallback"`):** On kernels/AppArmor profiles (such as Ubuntu 24.04 with `kernel.apparmor_restrict_unprivileged_userns=1`) where unprivileged userns remains blocked despite custom seccomp, fallback to `chromium_sandbox=False` is permitted **only** when explicitly enabled via `FAREN_BROWSER_ALLOW_NO_SANDBOX=1` (never silently degraded). When active, **`--security-opt seccomp=...` is OMITTED so Docker's strictly tighter default seccomp profile applies (`C4`)**, a `WARNING` is logged at startup, and `GET /api/health` surfaces `browser_sandbox_mode: "no_sandbox_fallback"` (`D1`).
5. **BrowserContext Hardening (`D2`), Lifecycle & Instance-Scoped Orphan Reaping:**
   - Every fetch runs in a fresh ephemeral `BrowserContext` (`try/finally` closed) with: `accept_downloads=False`, `permissions=[]`, `service_workers="block"`, resource routing aborting `image`/`media`/`font`, and strict top-level navigation validation rejecting non-`http://`/`https://` schemes (`file:`, `chrome:`, `data:`, `javascript:`).
   - Dedicated locked-inputs image `backend/faren/browser/image/Dockerfile` built via `uv run faren browser build`, persisting its immutable `sha256:...` Image ID to `browser_image_id` (or `FAREN_BROWSER_IMAGE_DIGEST`) and always launched by verified Image ID with `--pull=never`.
   - Labels: `--label faren.browser=1 --label faren.browser.instance=<sha256(resolved_browser_run_base_dir)[:12]>`.
   - Global `asyncio.Semaphore(1)`, auto-recycle Chromium/container every `25` pages (configurable), and transparent restart on crash/timeout/OOM.

### 3. Mandatory Runtime Flag Sets (`faren-browser`)

**Default Sandboxed Mode (`chromium_sandbox=True`, custom minimal seccomp):**
```text
docker run -d
  --init
  --pull=never
  --name faren-br-<boot_id>
  --label faren.browser=1
  --label faren.browser.instance=<instance_id>
  --log-driver=none
  --network=none
  --cap-drop=ALL
  --security-opt=no-new-privileges
  --security-opt=seccomp=<chrome-seccomp.json>
  --read-only
  --tmpfs /tmp:rw,nosuid,size=128m
  --shm-size=256m
  --user 10001:10001
  --memory=1g
  --memory-swap=1g
  --cpus=1
  --pids-limit=256
  -v <browser_run_dir>/egress.sock:/run/faren/egress.sock
  -v <browser_run_dir>/control.sock:/run/faren/control.sock
  -v <browser_run_dir>/token:/run/faren/token:ro
  <verified_browser_image_id>
```

**Explicit Fallback Mode (`FAREN_BROWSER_ALLOW_NO_SANDBOX=1` — Docker default seccomp, NO custom seccomp):**
Identical to above EXCEPT `--security-opt=seccomp=<chrome-seccomp.json>` is **omitted** (Docker's default seccomp applies) and `-e FAREN_BROWSER_NO_SANDBOX=1` is passed so the daemon launches Chromium with `chromium_sandbox=False`.
