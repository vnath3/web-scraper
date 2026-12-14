# Roadmap

This is a living list. Move an item to the "BUILT (moved from above)"
section below once implemented — don't just delete it. That keeps a
record of what was intentionally simple at each stage, so a future
session doesn't mistake a scoped-out feature for a missing bug.

## NOT YET BUILT (deliberately deferred)

- **Playwright/dynamic (JS-rendered) site fetching** — the current fetch
  layer is Places API only; there is no raw HTML scraping of JS-heavy
  sites.
- **Proxy rotation** — not needed yet since the Places API is the primary
  source and doesn't require it. Would only become relevant if direct
  site scraping is added later.
- **Scheduling/cron automation** — currently manual CLI invocation only.
- **Slack/Sheets/webhook export** — currently CSV export + Streamlit
  dashboard only.
- **Full CRM** — a minimal outcome-tracking layer exists (`status`, a
  single `notes` field, a single `follow_up_date`, and a "Due for
  follow-up" pull-filter in the dashboard — see DECISIONS.md), but these
  three remain deliberately out of scope beyond that:
  - **Contact history / multiple touch logging** — `notes` is one
    overwritten field, not a log of every call/email/visit.
  - **Automated reminders/notifications** — "Due for follow-up" is a
    pull (you check the dashboard), not a push (no emails, no alerts).
  - **Task boards** — no kanban/pipeline view beyond the `status` dropdown.
  - Also still true: no sync to any external CRM.
- **Multi-user access to the dashboard** — currently single-user,
  local-only, no auth.
- **Engagement / demo-link tracking (persistent-store half)** — the
  browser-side event firing can be built against the demo pages
  independently, but the capture endpoint and `link_events` storage cannot
  ship until a persistent host exists (same dependency as dashboard
  deployment). Tracked separately so the demo-JS half isn't mistaken for
  "done" when only the storage half is blocked.
- **Multi-client (multi-tenant) engagement analytics** — v1 is
  single-tenant (our own leads). The `link_events` schema carries a
  `tenant_id` column from day one so this is a filter/config change later,
  not a migration — but tenant isolation, per-tenant auth, and any
  client-facing analytics view are explicitly out of scope for now.
- **Client-facing "behind the scenes" analytics card** — a
  demo/showcase concept (owner-facing traffic-source + engagement card) is
  being designed separately as pure collateral, not wired to live data
  yet. Listed here so it's on record as an intended future surface for the
  same event data, not a missing piece.
- **DPDP / consent model for behavior tracking** — gating item before
  scaling volume or shipping the multi-client product (same category as the
  existing TRAI/DND and DLT/SMS risks). v1 internal-use tracking proceeds;
  a consenting-visitor + visible-notice model is required before the
  sellable version.
- **WhatsApp Business API / managed outreach product** — the dashboard's
  "Send WhatsApp" action is deliberately just a `wa.me` link (manual
  review, one message at a time — see DECISIONS.md). Moving to the actual
  WhatsApp Business API (DLT registration, Meta template approval,
  per-message cost) is only worth the onboarding lift if this becomes a
  send-on-someone's-behalf managed product at volume, not for personal
  low-volume use. Not started.

## BUILT (moved from above)

_(nothing moved yet)_
