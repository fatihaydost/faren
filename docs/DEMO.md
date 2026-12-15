# Faren v1.0 — 10-Minute Live Demo Script

This walkthrough exercises the full Faren v1.0 loop locally against the built-in breakable fixture site (`http://127.0.0.1:8765`), demonstrating starter templates, schema locking, `$0` scripted steady state, change-triggered briefings, `$0` preference filtering, human-in-the-loop MCP actions, Telegram delivery, autonomous self-healing, and Agent X-Ray.

---

## Prerequisites

1. **Dependencies & sandbox image** (run once):
   ```bash
   uv sync
   uv run faren sandbox build
   # Optional (required only for Tier 3 JavaScript SPA sources):
   uv run faren browser build
   ```
2. **Optional OpenRouter API key** (`:free` models enforced by default; never billed unless `FAREN_ALLOW_PAID_MODELS=1`):
   ```bash
   mkdir -p ~/.config/faren && chmod 700 ~/.config/faren
   cat <<'EOF' > ~/.config/faren/.env
   OPENROUTER_API_KEY=sk-or-v1-your-key-here
   # Optional Telegram push alerts (leave unset to stay web-only):
   # TELEGRAM_BOT_TOKEN=123456:your-bot-token
   # TELEGRAM_CHAT_ID=your-numeric-chat-id
   EOF
   chmod 600 ~/.config/faren/.env
   ```
   > **Offline mode:** Even without an API key, `uv run faren demo` boots with pre-seeded sources, host fallback briefings, `$0` preference rules, and the full X-Ray / Settings UI.

3. **Start the local demo backend + breakable fixture site** (Terminal 1):
   ```bash
   uv run faren demo
   ```
   - Faren API: `http://127.0.0.1:8000`
   - Breakable fixture site: `http://127.0.0.1:8765/announcements`

4. **Start the web interface** (Terminal 2):
   ```bash
   cd frontend
   npm install
   npm run dev
   ```
   Open `http://127.0.0.1:5173`. Pick **Türkçe / English** under **Settings → Interface language** at any time to switch both the UI and server-generated briefings live.

---

## Minute 0–2: Starter Templates & Explore → Schema Lock

1. Click **`+ Add source`** (`+ Kaynak ekle`) in the sidebar.
2. In the **Starter Templates** strip, click **Scholarships & Grants** (*Burs & Hibe İlanları*):
   - Observe the goal and page reading mode (`static_http`) prefill automatically.
   - Click **Install starter skill** to install the curated `scholarships-grants-triage` Markdown+YAML skill (`is_builtin=true`; clicking a second time transitions cleanly to the `Installed` chip).
3. Enter the local fixture URL `http://127.0.0.1:8765/announcements` and name it **Scholarship Board**, then click **Start Explore**.
4. Wait for the Explorer agent to inspect the page, run its candidate extractor inside the `--network=none` Docker sandbox, and present sample records.
5. Click **Approve & Lock Schema**. Future checks will enforce the locked fields and record key automatically.

---

## Minute 2–4: Independent Verification (Probation) → `$0` Steady State

1. Open **Scholarship Board** and click **Check now** (`Şimdi kontrol et`) twice (you can optionally switch the fixture from `v1` to `v1b` between checks):
   ```bash
   curl -s -X POST http://127.0.0.1:8765/_fixture/mode \
     -H 'Content-Type: application/json' -d '{"mode":"v1b"}'
   ```
2. After two clean independent checks, the source badge graduates from **Verifying** (`Doğrulama 1/2`) to **`Auto ($0)`**.
3. Click **Check now** once more with no site changes:
   - Open the **X-Ray** drawer and verify the run timeline shows `0 LLM calls / $0.00` for steady-state scripted checks.

---

## Minute 4–7: Radars, Preference Rules, HITL MCP & Telegram

1. **Create a Radar** under **Radars**, attach **Scholarship Board**, reset the fixture to `v1` once (if you switched to `v1b` during probation) and run a sync check, then trigger a real per-record change (`v1 → v2`):
   ```bash
   curl -s -X POST http://127.0.0.1:8765/_fixture/mode \
     -H 'Content-Type: application/json' -d '{"mode":"v1"}'
   # Click "Check now" once to sync back to v1, then switch to v2:
   curl -s -X POST http://127.0.0.1:8765/_fixture/mode \
     -H 'Content-Type: application/json' -d '{"mode":"v2"}'
   ```
2. Run the Radar (or click **Check now**). The change-triggered Analyst wakes up, applies your installed **Scholarships & Grants** skill, produces a consolidated briefing and web alert with host-verified links, and pushes a plain-text Telegram summary if Telegram is enabled.
3. **Give `👍 / 👎` feedback** on an alert item (or tap the inline `👍 / 👎` button in Telegram):
   - Go to **Settings → Preferences** (`Ayarlar → Tercihler`).
   - Click **Distill from feedback** (`Geri bildirimden kural çıkar`) — runs deterministically at **`$0`** by default — or create a manual **`mute`** / **`boost`** rule (for example, mute `"Sponsored"`).
   - When all changes in a subsequent check match `mute` rules, Faren suppresses the brief and Telegram alert **before** calling the Analyst (`$0.00` LLM).
4. **Human-in-the-Loop MCP Actions (optional):**
   - Under **Settings → MCP Servers**, register a Streamable HTTP MCP server, click **Discover**, and set a write tool to **`Requires approval`** (tools always start **`Disabled`**).
   - When the Analyst proposes a follow-up action, open the **Actions** panel, inspect or edit the JSON arguments, and click **Approve & run** (or **Reject** to skip safely).
5. **Telegram Delivery (optional):**
   - Under **Settings → Preferences**, inspect the masked chat ID status, toggle **Enable Telegram alerts**, and click **Send test message** to verify delivery.
   - Inline `👍 / 👎` feedback callbacks sync automatically when Faren's background scheduler is running (`uv run faren`), or on demand via `POST /api/telegram/poll-callbacks` (preserving any existing web feedback notes).

---

## Minute 7–9: Autonomous Self-Healing (`v3_redesign`)

1. Break the fixture's HTML layout by switching it to `v3_redesign`:
   ```bash
   curl -s -X POST http://127.0.0.1:8765/_fixture/mode \
     -H 'Content-Type: application/json' -d '{"mode":"v3_redesign"}'
   ```
2. Click **Check now** on **Scholarship Board**:
   - The existing `v1` extractor returns zero records.
   - The grounded **Health Canary** inspects the snapshot and confirms layout drift (`confirmed_drift`) rather than a legitimately empty site (`empty_ok`).
   - Last healthy records remain visible with a calm **Stale** (`Bayat`) indicator — zero data is dropped.
   - The bounded **Repairer** generates a narrow patch (`v1 → v2`), validates it via disk-only shadow replay inside the offline Docker sandbox, and transitions the source to post-repair verification (`probation`).
3. Click **Check now** again: `v2` succeeds live, the source returns to **Healthy** (`Sağlıklı`), and subsequent unchanged runs return to **`$0.00`**.

---

## Minute 9–10: Agent X-Ray, Version Diff & Rollback

1. Click **X-Ray** (`Röntgen`) in the source header:
   - **Timeline & Usage:** review persisted run events, 7-day token totals, and daily verification/repair counters.
   - **Spec History & Diff:** inspect the immutable `v1 → v2` unified diff side by side.
   - **Manual Hood:** test an edited extractor with **Dry-run** inside the offline sandbox, or click **Rollback** to restore `v1` cleanly without losing audit history.
   - **Snapshots:** inspect redacted HTML/text previews (PDF snapshots remain strictly sandbox-only).

---

## Cleanup

Stop both terminals with `Ctrl+C`. To verify zero leftover sandbox containers exist:

```bash
docker ps -a --filter label=faren.sandbox=1
```
