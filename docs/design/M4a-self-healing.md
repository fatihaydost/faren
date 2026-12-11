# M4a Design — Self-Healing Status, Repair Trigger & Manual Rebaseline (`Set A — Offset`)

- **Status:** Approved (Fable Regate `APPROVE`; incorporates `C1–C9`, `D1–D6`, `m1–m10`, `n1–n9`)
- **Scope:** Calm Turkish UI inside the existing Source Workspace (`StateBanner.tsx`, `ChangeFeed.tsx`, `SourceHeader.tsx`, `App.tsx`, `app.css`) shipped in two cohesive vertical slices:
  - **Slice 1 (`M4a-1`):** Two-step manual `rebaseline` on `key_drift` + calm `ChangeFeed` `manual_rebaseline` info row (`C9`, `m8`) + M3/M2c hardening (`H5`).
  - **Slice 2 (`M4a-2`):** Live `confirmed_drift` / `repairing` / post-repair `probation` banners + manual `"Otomatik onarımı dene"` button (hidden when LLM unconfigured per `C8`/`m8`).
- **Non-Goals:** No new top-level navigation tabs, no manual theme toggle, no raw code editor (M5 X-Ray), no inline `style=` attributes, no hardcoded colors/fonts, no English jargon.

## 1. Visual States & Copy (`D1` Strict Turkish, `m8`)

All UI additions use existing Set A tokens (`--surface`, `--border`, `--warn`, `--danger`, `--accent`, `--ok`, `--text`, `--muted`, `>= 44px` tap targets, `0` horizontal overflow at `360px`):

| Operational State | Banner Title (TR) | Body Copy (TR) | Primary Action |
|---|---|---|---|
| `key_drift` (`needs_attention`, Slice 1) | `Sitedeki tüm kayıt kimlikleri birden değişti.` | Existing key-drift explanation + two-step manual baseline reset | Two-step **`Güncel listeyi yeni başlangıç noktası yap`** (`m8`): Step 1 opens inline confirmation panel explaining: *"Eski kayıtlar arşivlenir ve sitenin güncel kayıtları yeni başlangıç noktası olarak kaydedilir. Eski kayıtlara ait geri bildirimler temizlenir; bu işlem bildirim veya dil modeli çağrısı üretmez."* → Step 2 **`Onayla`** (`POST /api/sources/{id}/rebaseline` with `{ "confirm": true }`) / **`Vazgeç`**. (In Slice 2, when `extractor_kind === "code"` AND `llm_configured === true`, also shows **`Otomatik onarımı dene`**.) |
| `manual_rebaseline` in `ChangeFeed` (Slice 1, `C9`) | `Başlangıç listesi yenilendi` | Calm non-incident info card (`archived_count` arşivlendi, `new_baseline_count` yeni başlangıç kaydı) — NEVER styled as red incident, NEVER triggers `StateBanner` active-incident derivation (`recordView.ts` explicitly excludes `reason === "manual_rebaseline"`!). | None |
| `confirmed_drift` (Slice 2, `m8`) | `Sayfa düzeni değişti` | When `llm_configured`: `Kaynak sayfası değiştiği için mevcut çıkarıcı sonuç üretemedi. Otomatik onarım sıraya alındı; son sağlıklı kayıtlar korunuyor.` (When LLM unconfigured, `confirmed_drift` is never entered per `C8`.) | None (live SSE updates to `repairing`) |
| `repairing` (Slice 2, `m8`) | `Çıkarıcı otomatik onarılıyor…` | `Faren güncel sayfa yapısına uygun yama üretip yalıtılmış ortamda test ediyor (Deneme {attempt}/2). Son sağlıklı kayıtlar görünür kalır.` | Disabled status pill `Onarım sürüyor…` (no spinner slop) |
| `consecutive_suspect_escalation` / exhausted repair (`needs_attention`, Slice 2) | Existing attention heading | When `latest_repair_attempt?.status` is `"failed" | "exhausted" | "rejected_shadow"`: appends calm Turkish note (`"Otomatik onarım denemeleri başarısız oldu; yeniden deneyebilir veya kaynağı yeniden inceleyebilirsiniz."`) | Only when `extractor_kind === "code"` AND `llm_configured === true`: **`Otomatik onarımı dene`** (`POST /api/sources/{id}/repair` → `202`) alongside existing **`Yeniden incele`** (`m8`) |
| Post-repair `probation` notice (Slice 2, `C7`) | Quiet info banner when `health_state === "probation"` (`latest_repair_attempt?.status === "succeeded"`) | `Çıkarıcı otomatik onarıldı (sürüm v{N}). Yeni sürümle ilk canlı kontrol tamamlanana kadar son sağlıklı kayıtlar görünür kalır; Doğrulama {k}/{required} bitince Otomatik ($0) moda geçer.` | Existing **`Şimdi kontrol et`** button |

## 2. Error Localization & Safety

- All new API errors (`409` active run/repair/exploring/confirmed_drift/daily repair cap/healthy, `400` builtin extractor cannot be repaired, `422` confirm required / rebaseline validation failure, `502` live fetch failed, `503` sandbox/LLM unavailable) route through scoped Turkish formatters (`formatRebaselineErrorMessage`, `formatRepairErrorMessage`, and narrowed `localizeApiErrorDetailTr` in `recordView.ts` per `M4a-1 m2`/`W3`) so raw English backend details never appear and rebaseline-specific messages never leak onto `/repair` or `/run` errors.
- Manual baseline reset requires explicit two-step confirmation (`{ "confirm": true }`) and disables duplicate clicks (`aria-busy="true"`).
- `SourceDetailDTO` exposes optional read-only `latest_repair_attempt: RepairAttemptSummaryDTO | null` and `repair_attempts_for_incident: int` in Slice 2 (and `/api/health` already exposes `llm_configured: bool`, which `App.tsx` reads cleanly to hide `"Otomatik onarımı dene"` when LLM is unconfigured per `m8`).
