# M8 — Hybrid UI Redesign (Radar band + Signal inbox + Calm desk)

Status: Approved by owner (direction "hybrid", 2026-12-15). Visual-only milestone; no API or
backend change.

## Intent

Faren v1.0 works, but every screen gives everything the same weight: the schedule form takes a
full card above the data, the Analyst brief sinks to the bottom of the radar page, and the top
bar scatters language, settings, actions, alerts and connection state. The goal is a UI that is
user-friendly, professional, functional and good-looking: bold, plain and recognisably Faren.

Inspiration (spirit only, nothing copied): Claude Desktop (calm sidebar, reading column),
Antigravity Agent Manager (an inbox of agent events with the detail beside it), umpteenth
(task list with run state). Direction mockups: A "Calm desk", B "Signal inbox", C "Radar
cockpit"; the owner picked the hybrid.

## Goals

1. **Radar band (from C).** Source and radar pages open with a deep-green band: title, meta,
   a stat strip with large numbers, the main actions, and a halftone radar scope drawn in the
   brand's own dot language. Changed records (source) or sources with unread alerts (radar)
   appear as vermilion echoes on the scope. Decorative only (`aria-hidden`).
2. **Calm desk (from A).** Calm sidebar: Alerts and Actions entries with counts at the top,
   then the Radars and Sources lists, and a sticky footer holding Settings. The interface
   language moved into Settings ("Interface language", each option named in its own language),
   so neither the sidebar nor the mobile bar carries a language switch. The top bar keeps only the breadcrumb and the live status. Schedule controls
   collapse into one compact toolbar row of chips. (Nesting sources under their radar was
   deferred: it would split the single "Watched sources" navigation that keyboard handling and
   tests rely on.)
3. **Signal inbox (from B).** The alerts view reads as an inbox: a clean list of signal rows
   with severity, source, time and read state, styled like an agent event stream.
4. **One system.** One radius scale, one card style, one button pair, consistent badges and
   tables; light and dark both first-class; 360 px mobile kept.

## Non-goals / anti-goals

- No backend, API, OpenAPI or data-flow change; no new runtime dependency.
- Brand stays: Offset palette, Atkinson Hyperlegible Next, Halftone Sweep logo. `tokens.css`
  locked tokens keep their values (`tokens.test.ts`).
- No inline `style=` attributes (existing a11y tests forbid them). No motion that ignores
  `prefers-reduced-motion`. Nothing that breaks Firefox (owner's browser).
- Not a rewrite of feature panels (X-Ray, Settings tabs, Explore): they inherit the new system
  through shared classes, not new markup.

## Approaches considered

- **A Calm desk** — calmest, least distinctive. **B Signal inbox** — best for acting on agent
  output, pushes the records table aside. **C Radar cockpit** — boldest and most on-brand, too
  loud for every screen. **Chosen: hybrid** — C's band on source/radar heads, B's stream for
  Signals, A's calm reading layout and sidebar everywhere else.

## Design decisions

- Shell: `AppShell` sidebar restructured; Signals/Approvals/Settings/language/status move out of
  the top bar. Tests that scoped those controls to `header.topbar` move to the sidebar; their
  assertions (labels, badges, `aria-current`, status text) stay.
- New `RadarScope` component: pure SVG, deterministic dot layout (5 rings, sizes fading behind
  the sweep), echoes placed by a stable hash of their key so they do not jump between renders.
- `SourceHeader` and the radar workspace header render inside `.hero-band`; stats come from
  existing DTO fields only (`active_record_count`, `latest_run_summary`, `next_run_at`,
  `member_count`, `unread_alert_count`).
- `ScheduleBar` keeps every control (tests drive them) but is styled as a chip toolbar with a
  switch-style checkbox.
- Dark mode: band uses the deep primary-950 ground with mint dots; vermilion echo stays.

## Anti-slop pass (taste-skill audit)

`copy-lint` and `consistency` from taste-skill were run against the live app; marketing-page rules
(hero, nav, per-section visuals) do not apply to an app and were ignored. Applied: stat strips
replaced by one status sentence, sentence-case labels, no static card shadows or accent stripes,
priority/provenance/scope as text instead of chips, icon-only repeated feedback buttons (words kept
for assistive tech), plain record links, flattened create form and X-Ray timeline, one 12px card
radius, button hover/press layer, 7:1 band body text, correct heading order.

## Verification

- `npm run typecheck`, `npm test` (377 → all green, updated scoping only), `npm run build`.
- Live screenshots against the demo API: source, radar, signals, approvals, settings, create
  source; light and dark; 1440×900 and 360×800; TR and EN.
- README screenshots refreshed per the standing documentation rule.
