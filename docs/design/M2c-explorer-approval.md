# Faren — M2c Explorer, Preview Approval & Probation UI Design Specification

- **Status:** Approved (`Fable kararı, sahip vetosu açık` — Fable 5.2 plan gate `APPROVE` with `C1–C11`, `D1–D6`, and `n1–n6` applied; owner veto open)
- **Date:** 2026-12-10
- **Parent Specs:** `docs/spec/architecture.md` (Approved v1.5, §1.3, §3.6, §3.8, §3.9, §6 M2c), `docs/design/M1-live-table.md` (Set A `Offset Stone` + `Offset Night`, locked by Fable)
- **Brand & Token Rules:** Strictly inherits Set A tokens from `frontend/src/styles/tokens.css`, self-hosted `Atkinson Hyperlegible Next` (zero external network requests), dual theme via `prefers-color-scheme` (still NO manual theme toggle — deferred to M5), `#E0304E` (`--mark`) never normal text color, `>= 44px` tap targets, zero horizontal scroll at `360px`, **strictly Turkish UI copy (`tr-TR`, `D1`)**.

---

## 1. Design Continuity, Terminology (`D1`) & Scope Guardrails

M2c extends the calm M1b workspace **without** introducing M3–M7 chrome (no scheduler interval picker, no Analyst brief/feedback `👍/👎`, no Agent X-Ray drawer, no manual code editor, no Secrets UI, no manual theme toggle, and **no replay UI button** — replay is API-only in M2c per `D5`).

### Turkish UI Terminology (`D1`, owner veto open)
Internal architecture terms (`probation`, `Schema Lock`, `Explorer`, `Canary`) map to calm, natural Turkish in all user-facing copy:
- `probation` → **`Doğrulama {k}/{N}`** (e.g. `Doğrulama 0/2`, `Doğrulama 1/2`)
- `Schema Lock` → **`şema kilidi`**
- `Explorer` → **`Sayfa inceleme`** / **`Sayfa inceleniyor`**
- `Canary` → **`Bağımsız doğrulama`**
- `scripted` (only when `extractor_kind === "code"`, `D2`) → **`Otomatik ($0)`**

### Design Ruling Record (`D4` / M1b Opus `W2`)
- In `SourceHeader`, `Bayat` (`is_stale === true`) alongside `İlgilenmeniz gerekiyor` (`health_state === "needs_attention"`) is **intentional**: `health_state` communicates severity/actionability while `is_stale` communicates data freshness (`records` are from `last_healthy_at`). Both axes remain explicit and icon+text labeled.

---

## 2. User Journeys & Surface Layout

### 2.1 Adding a New Source (`+ Kaynak ekle`)
- **Desktop Sidebar:** Quiet full-width button `+ Kaynak ekle` (`min-height: 44px`, `.nav-add`) placed directly below the `Kaynaklar` section header so it is always reachable without cluttering the topbar.
- **Mobile (`<= 720px`):** Same `+ Kaynak ekle` action item at the bottom of the `.mbar-menu` source switcher dropdown (separated by `1px solid var(--hair)`, `min-height: 44px`).
- **Workspace View (`explore-create`):** Selecting `+ Kaynak ekle` displays a focused, calm inline panel inside `<main>` (max-width `680px`, single surface card on `--surface` with `1px solid var(--hair)` border — keyboard-friendly & `360px`-clean):
  - **Heading:** `Yeni kaynak ekle`
  - **Fields (every `<input>`/`<textarea>` has explicit `id` + `name` + `<label htmlFor>`, `min-height: 44px`):**
    1. `Kaynak adı` (required, e.g. `Üniversite Burs Duyuruları`)
    2. `Sayfa URL'si` (required, `type="url"`, absolute `http://` or `https://` validated client + server)
    3. `Ne takip edilsin? (isteğe bağlı)` (`<textarea>`, 2 rows, `maxLength={500}`, e.g. `Burs başlıkları, son başvuru tarihleri ve aylık tutarlar`)
  - **Actions:**
    - Primary CTA: `Sayfayı incele` (`POST /api/sources/explore` with `Content-Type: application/json`; busy state `Başlatılıyor…`)
    - Secondary quiet CTA: `Vazgeç` (returns to previously selected source or empty workspace)
  - **Sync vs Async Error Boundary (`D3`):**
    - **Synchronous inline form errors (`4xx`/`503`):** URL syntax errors, non-`http(s)` scheme, URL containing userinfo (`user:pass@`), literal-IP SSRF rejection, unconfigured LLM (`503`), and single-active-exploration concurrency conflict (`409`, `C9`). Form stays open preserving user inputs and displays a sanitized single-line inline alert.
    - **Asynchronous workspace session failures (`202` → `explore_sessions.state === "failed"`):** DNS/SSRF resolution rejection, HTTP fetch error, sandbox dry-run exhaustion, or turn/token/deadline cap. The new source is selected immediately and surfaces the failure calmly in Sub-state C below.

### 2.2 Sidebar & Header Graduation Signals (`D1`, `D2`)
- **Graduation Indicator (orthogonal to Health indicator, always icon + text, tabular-nums):**
  - `exploring`:
    - `latest_explore_state === "running"`: `Sayfa inceleniyor…`
    - `latest_explore_state === "awaiting_approval"`: `Onay bekliyor` (`--accent-text` with tiny `7px` `--mark` dot — calm attention)
    - `latest_explore_state === "failed"`: `İnceleme başarısız`
    - Canary failure return (`schema_locked === true` and no active `running`/`awaiting_approval` session): `Yeniden inceleme gerekli`
  - `probation`: `Doğrulama {verified}/{required}` (e.g. `Doğrulama 0/2`, `Doğrulama 1/2`, quiet neutral/spruce tone)
  - `scripted`: **`Otomatik ($0)`** indicator shown in `SourceHeader` **strictly when `graduation_state === "scripted"` AND `extractor_kind === "code"` (`D2`)** — built-in (`extractor_kind === "builtin"`) sources keep their exact M1b header appearance unchanged.
- **Sidebar secondary line priority:**
  - `exploring`: `Onay bekliyor` / `Sayfa inceleniyor…` / `İnceleme başarısız` / `Yeniden inceleme gerekli`
  - `probation`: `Doğrulama 1/2 · 6 kayıt` (or health warning if stale/suspect)
  - `scripted`: unchanged M1b format (`Sağlıklı · 6 kayıt`, etc.)

### 2.3 Exploring State Workspace (`graduation_state === "exploring"`, `C5`)
- **Global rule (`C5`):** While `graduation_state === "exploring"`, **`Şimdi kontrol et` is hidden across ALL sub-states** (both brand-new `active_spec_version === null` sources and sources returned to `exploring` after a failed independent verification). If `active_spec_version !== null`, existing `Kayıtlar` remain readable in read-only mode below the exploration panel.
- **Sub-state A — `explore_session.state === "running"`:**
  - Calm status card (`role="status"`, `aria-live="polite"`):
    - Heading: `Sayfa inceleniyor`
    - Progress metadata: `Tur {turns_used}/8 · {total_tokens} token` (live-updated via `explore.updated` SSE without page reload)
    - Quiet explanatory line: *"Sayfa yapısı çözümleniyor, çıkarıcı kod ağsız Docker sandbox içinde test ediliyor."*
- **Sub-state B — `explore_session.state === "awaiting_approval"` (Önizleme Onayı ve Şema Kilidi):**
  - Top contextual banner: **Önizleme onayınızı bekliyor.** *"Onayladığınızda şema ve kayıt kimliği kilitlenir (şema kilidi); kaynak Doğrulama (0/2) aşamasına geçer."*
  - **Section 1 — Çıkarılan Örnek Kayıtlar (`preview_records`, up to 10 shown):**
    - Uses the same calm tabular / mobile card renderer (respecting `FieldDef.label` if provided, safe `http(s)` link check, `track_changes=false` columns muted/clearly marked).
    - Summary metadata: `{preview_record_count} örnek kayıt · {turns_used} tur · {total_tokens} token`
  - **Section 2 — Kilitlenecek Şema ve Beklentiler (compact hairline summary):**
    - `Kayıt kimliği:` monospace field badges (e.g. `id`)
    - `Alanlar:` field list with `label` (or `name`), type badge (`str`, `date`, `int`, `url`, …), `Zorunlu` / `Değişiklik izlenir` tags
    - `Güvenlik beklentileri:` `En az {min_records} kayıt · En fazla %{max_churn_ratio*100} değişim · Boş liste yasak` (reflecting host-clamped `Expectations`)
    - Collapsible `<details>` labeled **`Model notu`** showing single-line sanitized `candidate_spec.summary` (`<= 500` chars; no raw code editor in M2c — deferred to M5).
  - **Approval Actions Row (`>= 44px` buttons):**
    - Primary CTA: **`Onayla ve izlemeyi başlat`** (`POST /api/explore-sessions/{session_id}/approve`)
    - Secondary toggle/form: **`Geri bildirimle yeniden dene`** — reveals optional single-line feedback input (`id`/`name`, `maxLength={500}`, placeholder: `"Örn: Başlık yerine burs adını al, görüntülenme sayısını izleme"`) + `Yeniden incele` submit (`POST /api/explore-sessions/{session_id}/reject` with `{ retry: true, feedback_note }`)
    - Quiet cancel action: **`İptal et`** (`POST /api/explore-sessions/{session_id}/reject` with `{ retry: false }`; when `active_spec_version === null`, also offers `Kaynağı sil` via `DELETE /api/sources/{source_id}`)
- **Sub-state C — `explore_session.state === "failed"` or `"rejected"`:**
  - Calm alert banner showing sanitized single-line `failure_reason` (or `"İnceleme iptal edildi"`) + **`Yeniden incele`** button (with optional feedback input) + `Kaynağı sil` when `active_spec_version === null`.
- **Sub-state D — Bağımsız Doğrulama Başarısızlığı Dönüşü (`latest_probation_failure !== null` while `graduation_state === "exploring"`):**
  - Calm danger-bordered banner explaining: *"Bağımsız doğrulama, çıkarıcı çıktısıyla uyuşmadı. Kaynak yeniden incelemeye döndü; şema kilidi ve mevcut kayıtlarınız korundu."*
  - **Bağımsız Doğrulama Karşılaştırma Tablosu (`diff_table`):** Compact table comparing `Alan / Anahtar`, `Bağımsız doğrulama`, `Çıkarıcı çıktısı`, and `Durum` (`Eşleşti` / `Farklı` / `Eksik`) — stacks cleanly as cards at `360px` with zero horizontal overflow.
  - Primary CTA: **`Şemayı koruyarak yeniden incele`** (`POST /api/sources/{source_id}/re-explore` with `{ confirm_schema_reset: false }`).
  - Explicit secondary action behind a two-step inline confirmation checkbox + button (NEVER accidental): **`Şema kilidini sıfırlayarak baştan incele`** (`confirm_schema_reset: true`). Explicitly states: *"Onayladığınızda mevcut kayıtlar ve başlangıç durumu sıfırlanır; geçmiş değişiklik akışı korunur."*

### 2.4 Probation State Workspace (`graduation_state === "probation"`)
- Full M1b Live Table + Change Feed works identically (monitoring runs normally, records & diffs update live).
- Calm informational banner above tabs:
  - **`Doğrulama {probation_verified_runs}/{probation_required_runs}`:** *"Bağımsız doğrulama aşamasında. İki farklı kayıt kümesi doğrulandığında kaynak sıfır LLM maliyetiyle otomatik ($0) moda geçer; değişiklik olmayan kontrollerde LLM çağrılmaz."*
- When `probation_verified_runs` reaches `2/2`, SSE `graduation.changed` updates the UI live to **`Otomatik ($0)`** (`scripted` + `extractor_kind === "code"`) and removes the verification banner cleanly without page reload.

### 2.5 Infrastructure Error Banner (`last_run_status === "sandbox_unavailable"`)
- Distinct calm warning banner (`StateBanner` & `SourceHeader`):
  - Header badge: `Sandbox erişilemiyor` (alongside preserved `Sağlıklı` badge — health state is NOT corrupted).
  - Banner copy: *"Docker sandbox ortamına ulaşılamadı. Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz. Docker çalışır duruma geldiğinde yeniden deneyebilirsiniz."* + single-line sanitized `last_error_message`.

### 2.6 M1b → M2c Table Improvements
- **Active-first ordering (`m8`/`W3`):** Active records always precede `Kalktı` (`gone`) records via `ORDER BY status ASC, record_key ASC` (reusing `idx_records_source_status` directly).
- **Schema Display Labels (`m3`):** Table column headers and ChangeFeed field labels check `FieldDef.label` first, falling back to the Turkish fixture map and formatted field name.
- **Server-derived Latest Run Summary (`m2`):** `RecordsToolbar` uses `detail.latest_run_summary` (computed on server for `created_at == sources.last_run_at AND quarantined == 0`, preserving `C1` truth even when `> 50` change events occur; note that row-level visual accents in `RecordsTable` still derive from loaded change events so accents beyond page 1 remain partial until loaded).

### 2.7 Pre-UI Hardware Reminder (`D6` / `n4`)
- Before starting frontend UI tasks (Task 8–10, with the explicit `adb devices` check at Task 9 start), remind Fatih about real-phone `adb reverse` verification of the M1b shell; if no phone is attached, work continues unblocked and `n4` remains explicitly open in `STATUS.md`.
