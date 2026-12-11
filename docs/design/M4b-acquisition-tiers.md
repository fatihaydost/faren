# M4b Acquisition Tiers — UI Design Note (Bilingual TR / EN)

- **Design System:** Offset (`Set A`, Light + Dark via `prefers-color-scheme`, self-hosted `Atkinson Hyperlegible Next`, pure CSS custom properties in `frontend/src/styles/app.css`, zero inline styles, zero external URLs, `>= 44px` controls).
- **Guiding Principle:** Calm, result-first UI. Most users should never need to think about HTTP vs headless browser vs PDF. Keep default `"Auto"` invisible during normal browsing and expose technical controls only where they help the user.

## 1. `ExploreCreatePanel` — Optional Acquisition Mode Selector (`D5`)
Add a compact optional `<select>` (explicit `<label>`, `name="fetch-tier"`, `min-height: 44px`) below the goal field in `ExploreCreatePanel`:

| Value | Turkish (`TR`) | English (`EN`) | Behavior |
|---|---|---|---|
| `""` (default) | `Otomatik (önerilen)` | `Auto (recommended)` | Sends `fetch_tier: null`; host runs fast HTTP and automatically switches to PDF when response carries `%PDF-` magic bytes. |
| `"browser"` | `Dinamik sayfa (Tarayıcı)` | `Dynamic page (Browser)` | Sends `fetch_tier: "browser"`; renders JS-heavy pages inside isolated `faren-browser` and captures XHR JSON. **Disabled when `browser_available === false` (`D5`).** |
| `"pdf"` | `PDF belgesi` | `PDF document` | Sends `fetch_tier: "pdf"`; validates PDF payload and parses strictly inside the offline sandbox. |
| `"static_http"` | `Standart web sayfası` | `Standard web page` | Sends `fetch_tier: "static_http"`; forces fast HTTP fetch. |

- Helper hint underneath (`className="explore-field-hint"`):
  - When `browser_available === true`:
    - `TR`: `Çoğu site için Otomatik yeterlidir. Yalnızca JavaScript ile yüklenen sayfalarda Tarayıcı seçeneğini kullanın.`
    - `EN`: `Auto works for most sites. Choose Browser only for pages that require JavaScript to load records.`
  - When `browser_available === false` (`D5`):
    - `TR`: `Tarayıcı seçeneği şu anda kapalı (tarayıcı görüntüsü hazır değil). Etkinleştirmek için önce tarayıcı görüntüsünü oluşturun.`
    - `EN`: `Browser mode is currently unavailable (browser image not built). Build the browser image first to enable it.`

## 2. Subtle Tier Indicator (`SourceHeader` & `ExploreWorkspace`)
- Do **not** add badge clutter for default `static_http` / `feed` sources.
- When `detail.fetch_tier === "browser"`: display a quiet meta item (`Tarayıcı` / `Browser`) alongside existing status pills in `SourceHeader` and in `ExploreWorkspace` schema summary.
- When `detail.fetch_tier === "pdf"`: display a quiet meta item (`PDF` / `PDF`).
- Never use raw internal terms (`tier`, `playwright`, `chromium`, `seccomp`, `egress`, `sandbox`, `static_http`, `xhr`) in user-facing labels.

## 3. Domain-Change Warning in Preview Approval (`ExploreWorkspace`, `D3`)
- If `session.candidate_spec.domain_changed === true` (e.g., an Explorer candidate promotes to a subdomain/different host such as `api.example.org`, which is NEVER fetched before user approval per `C1`), render a calm warning notice inside the schema summary box before the Approve button showing the **exact target address (`candidate_seed_url`)**:
  - `TR`: `Bu aday kaynak farklı bir alan adına yönleniyor (`<candidate_seed_url>`). Onaylamadan önce hedef adresi kontrol edin.`
  - `EN`: `This candidate points to a different domain (`<candidate_seed_url>`). Verify the target address before approving.`

## 4. Calm Error Localization (`recordView.ts`)
Map new M4b backend error codes/details without leaking raw English tracebacks:
- `browser_unavailable`:
  - `TR`: `Tarayıcı motoru şu anda kullanılamıyor. Docker çalışıyorsa tarayıcı görüntüsünü oluşturup yeniden deneyin.`
  - `EN`: `The browser engine is currently unavailable. Make sure Docker is running and the browser image is built, then try again.`
- `invalid_content_type` (PDF mismatch):
  - `TR`: `Hedef adres geçerli bir PDF belgesi döndürmedi.`
  - `EN`: `The target address did not return a valid PDF document.`
