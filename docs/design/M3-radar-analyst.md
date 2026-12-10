# Faren — M3 Multi-Source Radar, Analyst Briefs, Scheduler, Alerts & Feedback UI Design

- **Status:** Approved (`Fable kararı, sahip vetosu açık` — Fable 5.2 plan gate `APPROVE` with `C1–C10`, `D1–D6`, and `n1–n6` applied; owner veto open)
- **Date:** 2026-12-11
- **Parent Specs:** `docs/spec/architecture.md` (v1.6, §3.7, §3.9, §4.2, §6 M3), `docs/design/M1-live-table.md` (Set A `Offset Stone` + `Offset Night`), `docs/design/M2c-explorer-approval.md` (`D1–D5`)
- **Brand & Token Rules:** Strictly inherits Set A tokens from `frontend/src/styles/tokens.css`, self-hosted `Atkinson Hyperlegible Next` (zero external network requests), dual theme via `prefers-color-scheme` (still NO manual theme toggle — deferred to M5), `#E0304E` (`--mark`) never normal text color, `>= 44px` tap targets, zero horizontal overflow at `360px`, **strictly Turkish UI copy (`tr-TR`, `D1`)**.

---

## 1. Scope & Terminology Guardrails (`D1`)

M3 completes the **Core Spine MVP** by adding multi-source Radar grouping, calm change-triggered Analyst summaries (`Özet`), per-source automatic scheduling (`Zamanlama`), host-templated Web notifications (`Web Uyarıları`), and one-click `👍/👎` relevance feedback — **without** introducing M4–M7 chrome (no Repairer/rebaseline UI, no Agent X-Ray drawer, no manual code editor, no Secrets UI, no MCP/HITL queue, no Telegram settings, no manual theme toggle).

### Turkish UI Terminology (`D1`)
Internal engineering nouns map cleanly to natural Turkish across all user-facing copy (zero raw `Analyst`, `Brief`, `Fallback`, `Scheduler`, `Probation`, `Canary`, `Explorer`, `Schema Lock` jargon):
- `Radar` → **`Radar`** / **`Radarlar`**
- `Analyst Brief` → **`Değişiklik Özeti`** / **`Radar Özeti`**
- `status === "ok"` (LLM-authored text provenance, `D2`) → quiet **`Model özeti`** label distinguishing model-generated headline/summary/reason from deterministic host text
- `status === "fallback_host"` → **`Otomatik özet`** (quiet neutral tag explaining deterministic host summary when LLM is unavailable/skipped)
- `status === "pending"` → **`Özet hazırlanıyor…`** (brief transient state before `analyst.completed` SSE arrives)
- `priority` (`high` / `medium` / `low`) → **`Yüksek`** / **`Orta`** / **`Düşük`** (always icon + text, never color alone)
- `Alert` → **`Uyarı`** / **`Web Uyarıları`**
- `Feedback vote` (`up` / `down`) → **`İlgili`** (`👍`) / **`İlgisiz`** (`👎`)
- `Scheduler` → **`Otomatik kontrol`** (`Kapalı` / `Her 5 dk` / `Her 15 dk` / `Her 30 dk` / `Her 1 saat` / `Her 6 saat` / `Her 24 saat`)
- `notify_on_gone` → **`Kalkanları bildir`**

---

## 2. Layout & Navigation Extensions

### 2.1 Sidebar (`AppShell`) & Mobile Switcher (`<= 720px`)
- **Desktop Sidebar:**
  1. **`Radarlar` section** placed cleanly above `Kaynaklar`:
     - Quiet `+ Radar ekle` button (`.nav-add`, `min-height: 44px`, `PlusIcon`) directly below `Radarlar` label.
     - Each Radar item (`.nav-item`, `min-height: 44px`) shows:
       - Radar name (`.nm`)
       - Secondary line (`.mt`): `{member_count} kaynak` + `Duraklatıldı` if `status === "paused"`, or `{unread_alert_count} yeni uyarı` with tiny `7px` `--mark` non-text dot when unread alerts exist.
  2. **`Kaynaklar` section** (preserves M1b/M2c structure):
     - `+ Kaynak ekle` button (`.nav-add`, `min-height: 44px`).
     - Source secondary line keeps M2c priority, appending subtle `· Her {interval}` only when `schedule_enabled === true` and source is healthy/probation, or `Erişim hatası ({N})` when `consecutive_fetch_errors > 0` and last run was `fetch_error`.
- **Topbar (`desktop` + `mobile`):**
  - Beside the `Canlı` SSE connection pill, render a quiet **`Uyarılar`** button (`min-height: 44px`, `BellIcon` + label on desktop, compact icon + unread numeric pill on mobile) displaying a calm unread count badge (`--accent` background / `--on-accent` text, `tabular-nums`, or hidden when `0`).
  - Clicking `Uyarılar` switches the main workspace to the **Web Uyarıları** panel (or returns to previous view when clicked again).
- **Mobile (`<= 720px`) `.mbar-menu`:**
  - Keeps valid ARIA: Radars (when present) and Sources live inside separate labeled `role="listbox"` / `role="group"` regions, with `+ Radar ekle` and `+ Kaynak ekle` action buttons in `.mbar-add-wrap` separated by `1px solid var(--hair)`, all `>= 44px`.

### 2.2 Multi-Source Radar Workspace (`RadarWorkspace.tsx`)
When a user selects a Radar (or creates one via `+ Radar ekle`):
- **Create / Edit Form (`RadarCreatePanel`):** Focused calm surface card (`max-width: 680px`, explicit `id`/`name`/`htmlFor`, `min-height: 44px` controls):
  - `Radar adı` (required, max 120 chars)
  - `Odak / açıklama (isteğe bağlı)` (`<textarea>`, max 500 chars — guides cross-source summary relevance)
  - Member sources multi-select checklist (`>= 44px` label rows)
  - Primary CTA `Radarı oluştur` / `Değişiklikleri kaydet` + `Vazgeç`.
- **Radar Detail View:**
  - **Header:** Radar name, description, status badge (`Aktif` / `Duraklatıldı`), primary CTA **`Tüm kaynakları kontrol et`** (`POST /api/radars/{radar_id}/run` → `202 Accepted`, live-updated via SSE; disabled while batch run is in flight), quiet secondary actions `Duraklat` / `Devam ettir`, `Düzenle`, and two-step guarded `Radarı sil` (`D3`, explicitly stating: *"Bu işlem yalnızca radarı ve bu radara ait özet ile uyarıları siler; bağlı kaynaklar ve kayıtları bağımsız olarak korunur."* — disabled / `409` while a Radar batch run is in flight).
  - **Member Sources Strip:** Compact hairline list/grid of member sources showing name, graduation/health badge, schedule interval, active record count; clicking any member opens that source directly.
  - **Son Radar Özetleri (`BriefCard` list):** Chronological cross-source briefs synthesized whenever any member source detects confirmed changes (showing contributing source chips, headline, summary, prioritized scored items with host-verified links, and inline `İlgili`/`İlgisiz` feedback controls). When no changes have occurred yet: calm empty note *"Bağlı kaynaklarda yeni değişiklik olduğunda çok kaynaklı özet burada görünür; değişiklik yoksa dil modeli çağrılmaz ($0)."*

### 2.3 Source Workspace Additions
- **Inline Schedule & Radar Bar (`ScheduleBar.tsx`):**
  - Placed cleanly under `SourceHeader` (ONLY when `graduation_state !== "exploring"` so exploring/approval stays uncluttered).
  - Calm single-row hairline bar (wraps cleanly on `360px` mobile, all controls `>= 44px`, explicit `id`/`name`/`label`):
    - Toggle button/checkbox: `Otomatik kontrol` (`schedule_enabled`)
    - Interval `<select>`: `Her 5 dk` (`300`), `Her 15 dk` (`900`), `Her 30 dk` (`1800`), `Her 1 saat` (`3600`), `Her 6 saat` (`21600`), `Her 24 saat` (`86400`)
    - Radar `<select>`: `Bağımsız` (`null`) or any existing Radar name
    - Toggle/checkbox: `Kalkanları bildir` (`notify_on_gone`)
    - Quiet schedule metadata when enabled: `Sonraki kontrol: {timestamp}` (and backoff notice `Gecikmeli yeniden deneme ({consecutive_fetch_errors} hata)` when `consecutive_fetch_errors > 0`).
- **Latest Change Summary Card (`BriefCard.tsx`):**
  - Rendered cleanly above `Kayıtlar` / `Değişiklikler` tabs whenever the selected source has a recent brief (either source-specific or from its Radar). Probation sources also emit briefs/alerts (`C8`), clearly tagged with **`Doğrulama k/2`** so users know verification is still in progress.
  - Displays:
    - Header: `Değişiklik Özeti` + relative timestamp + provenance pill (`Model özeti` when `status === "ok"` per `D2`, `Otomatik özet` when `status === "fallback_host"`, or `Özet hazırlanıyor…` when `status === "pending"`) + optional `Doğrulama k/2` pill (if source is in `probation`) + contributing source pills (when cross-source)
    - Headline + concise calm summary paragraph
    - Scored item rows (`<= 15` items shown, plus host `"+N değişiklik daha"` footer if truncated): priority badge (`Yüksek` / `Orta` / `Düşük`, icon+text), record title + verified host-rendered clickable link (`isSafeHttpUrl` + `target="_blank" rel="noopener noreferrer"`), concise reason, and inline `FeedbackControls` (`İlgili` / `İlgisiz` + optional note).
- **One-Click Feedback Controls (`FeedbackControls.tsx`, `D1`):**
  - Rendered strictly on **`BriefCard` items** and **non-incident/non-bulk `ChangeFeed` cards** (explicitly NOT inside dense desktop `RecordsTable` cells).
  - Two quiet toggle buttons (`min-height: 44px`, `aria-pressed={vote === "up" | "down"}`):
    - `İlgili` (`ThumbsUpIcon`)
    - `İlgisiz` (`ThumbsDownIcon`)
  - Clicking an active vote toggles it off (`DELETE /api/feedback/{feedback_id}`).
  - Selecting a vote reveals a quiet compact single-line optional note input (`maxLength={280}`, `Not ekle (isteğe bağlı)` + `Kaydet`, `min-height: 44px`). (In M7, persisted notes will be treated as untrusted sanitized text before entering Analyst prompts.)

### 2.4 Web Notifications View (`AlertsPanel.tsx`, `D4`)
- Calm dedicated view inside `<main>` (max-width `820px`) showing host-templated Web alerts with cursor pagination (`50` per page, `Daha fazla yükle`; server retention prunes alerts/briefs older than `90` days):
  - Header: `Web Uyarıları`, unread count metadata, **`Tümünü okundu yap`** button (`POST /api/alerts/read-all`, disabled when unread === 0), and `Kapat` quiet button returning to workspace.
  - Each alert card:
    - Unread indicator (`2px` `--mark` left bar + `Yeni` `--accent-text` label, matching M1b row diff grammar; read cards sit calmly on `--surface`).
    - Severity badge (`Yüksek` / `Orta` / `Düşük`, icon+text), source/radar chip, optional `Doğrulama k/2` chip if emitted during probation (`C8`), timestamp, title, body.
    - **Verified Host-Rendered Links:** clickable chips (`>= 44px`, `isSafeHttpUrl` validated) opening the exact `record.url` in a new tab, PLUS quiet `Kaynağı aç` internal jump button and `Okundu` button (`POST /api/alerts/{id}/read`).
  - Empty state: *"Henüz web uyarısı yok. İzlenen kaynaklarda doğrulanmış bir değişiklik yakalandığında burada görünür."*

---

## 3. Pagination, SSE Continuity (`M1b m1`) & Pre-UI Hardware Reminder (`n4`)
- When SSE invalidations (`run.finished`, `analyst.completed`, `diff.computed`) trigger a background refresh while the user has loaded `> 50` records or events (via `Daha fazla yükle`), `useSourceMonitor` refetches with `limit = Math.min(loadedCount, 200)` instead of truncating back to 50 rows — preventing jarring scroll jumps during periodic scheduled runs.
- Radar/alert/feedback client state may be extracted into dedicated companion hooks (`useRadars` / `useAlerts`, `D6`) to keep `useSourceMonitor` focused and readable.
- Before starting M3 UI component tasks (Task 8), re-check `adb devices` for `n4` real-phone hardware verification; if no phone is attached, continue unblocked and keep `n4` open in `STATUS.md`.
