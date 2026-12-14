# Engagement Tracking: Storage Location Plan

This resolves one open question before any endpoint or tracking code is
written: **where does `link_events` data physically live**, given that the
event-capture endpoint must be publicly reachable (a lead's phone posts
events to it from the internet) while the dashboard runs locally on this
machine and cannot be posted to directly.

Nothing in this document is implemented yet. The `link_events` schema
(see [ARCHITECTURE.md](ARCHITECTURE.md) section 9) is designed but is
deliberately NOT added to `leadgen/storage.py` until a direction here is
approved — adding it prematurely would mean guessing at a schema shape
before knowing which store it lives in.

## The constraint

- **Capture endpoint**: must be public HTTPS, reachable from a lead's
  phone/browser when they open a demo link. Cannot be `localhost`.
- **Dashboard**: runs locally (`streamlit run leadgen/dashboard.py`),
  reads `data/leads.db` directly on disk. Not publicly reachable, and
  per [ROADMAP.md](ROADMAP.md) there's no plan yet to change that
  ("Multi-user access to the dashboard" is still deferred).
- Netlify (current demo-site host) is static-only — confirmed in
  [DECISIONS.md](DECISIONS.md), it cannot run the capture endpoint itself.

So the write side and the read side cannot be the same process on the same
machine, at least not yet. Something in the middle has to hold the data.

## Options, cheapest first

### (a) Free hosted DB — Supabase or Neon (Postgres) free tier

- **Cost**: $0 at this volume (hundreds of leads, low event volume per
  lead).
- **Persistence**: Real, durable Postgres. Caveat: **Supabase's free tier
  pauses a project after ~1 week of no API activity** — it needs a manual
  "restore" click in their dashboard to wake back up. For something with
  sporadic traffic (a lead opens a link once, maybe again days later),
  this is a real risk of silently losing events during a pause window, or
  the endpoint returning errors until someone notices and un-pauses it.
  Neon's free tier has a similar autosuspend-on-idle behavior, but wakes
  automatically on the next connection (no manual click) — better fit if
  this path is chosen.
- **How the endpoint writes**: any small serverless function (Supabase
  Edge Function, Vercel/Netlify function calling the Postgres REST API,
  etc.) — this reintroduces "need a persistent-ish host for the function"
  but serverless functions on these platforms are effectively free and
  don't need to be always-on the way a traditional server does.
- **How the dashboard reads**: two sub-options —
  - *Read cloud directly*: dashboard makes a live query to
    Supabase/Neon on each page load. Simplest code, but makes the
    dashboard's read path depend on network + a second credential
    (previously: pure local SQLite reads only). Also means the dashboard
    is down if Supabase is paused.
  - *Pull-sync into local `leads.db`*: a small sync step (CLI command or
    a button in the dashboard) pulls new rows since last sync into a
    local `link_events` table, deduping on the row's own monotonic
    identifier (see "Dedup key" below — not a hash of event content).
    Keeps the dashboard's existing "reads only from local SQLite" pattern
    intact — consistent with how the rest of this project works — at the
    cost of engagement data being only as fresh as the last sync.

### (b) Google Apps Script + Google Sheet as the endpoint

- **Cost**: $0, no new account — matches a pattern already used
  elsewhere in your projects (static frontend POSTing to a Sheet via an
  Apps Script Web App `doPost`).
- **Persistence**: the Sheet itself is the store, indefinitely, with no
  autosuspend/pause behavior like Supabase's free tier. Rows just
  accumulate.
- **How the endpoint writes**: the demo page POSTs JSON to the Apps
  Script Web App URL; the script appends a row per event. Bot-filtering
  (see below) happens inside the script before the row is written.
- **How the dashboard reads**: pull-sync only — there's no live SQL
  query against a Sheet the way there is against Postgres. A sync step
  reads new rows via the Sheets API (or `gspread`) and inserts them into
  local `link_events`, deduping on a monotonic row identifier (see "Dedup
  key" below, not on event content). This is the same shape as option
  (a)'s pull-sync path, just against a Sheet instead of Postgres.
- **Real limitations at scale**: Apps Script Web Apps have execution-time
  and daily-quota limits (generous for a personal/low-volume use case,
  not for high traffic), no real concurrent-write safety beyond Sheets'
  own throttling, and occasional cold-start latency on the first request
  after idle. None of this matters at current lead volumes (tens to low
  hundreds of link opens), but it's not a foundation to scale the
  multi-client product on.

### (c) Other zero/low-cost option — Cloudflare Workers + D1

- **Cost**: $0. Free tier is generous (100k requests/day, 5GB D1 storage)
  and doesn't autosuspend the way Supabase's free tier does.
- **Persistence**: D1 is a real SQLite-compatible database attached to
  the Worker — arguably the closest match to this project's existing
  SQLite-native approach.
- **How it writes**: the Worker itself *is* the public HTTPS endpoint —
  no separate host needed, it's serverless and always reachable.
  Bot-filtering logic lives in the Worker before the D1 insert.
- **How the dashboard reads**: pull-sync into local `link_events` (same
  shape as the other two options), via a small authenticated HTTP
  endpoint on the same Worker that returns new rows since a given
  timestamp/id.
- **Trade-off**: this is new tooling (Cloudflare account, Wrangler CLI,
  Workers deploy flow) that doesn't match any existing pattern in your
  projects, unlike (b). Technically the strongest fit; highest activation
  cost to stand up for the first time.

## The WhatsApp/Meta "phantom open" problem

When a demo link is sent over WhatsApp, WhatsApp's own servers fetch the
URL immediately (to generate the link preview card) — before any human
clicks it. If the tracking fires on page load server-side (e.g. a
1x1 pixel `<img>` beacon, or the endpoint logging every HTTP GET to the
page), this preview fetch is indistinguishable from a real visit and
inflates open counts with false positives. The same happens with other
messengers that generate link previews (Telegram, Slack, iMessage).

Two layers of defense, in order of strength:

1. **Architectural (primary defense)**: fire `page_open` from
   client-side JavaScript only — e.g. on `DOMContentLoaded`, or after a
   short delay — never from a server-rendered response or a static
   `<img>` beacon in the HTML `<head>`. Link-preview crawlers fetch the
   raw HTML and read `<meta>` tags; they do not execute JavaScript. This
   alone filters out virtually all preview-bot phantom opens, because the
   event genuinely cannot fire without a real browser rendering the page.
2. **Endpoint-side filtering (secondary net)**: additionally reject or
   flag events whose `User-Agent` matches known link-preview crawlers
   (`WhatsApp`, `facebookexternalhit`, `TelegramBot`, `Slackbot`, etc.).
   This is a static, well-known UA list and is cheap to check in whichever
   endpoint is chosen (Apps Script, Worker, or serverless function) before
   the row is written. IP-range matching against Meta's crawler ASNs is
   more accurate but heavier to maintain — skip it for v1; the JS-only
   firing + UA check together are enough at this stage.

## Dedup key for pull-sync

The pull-sync step needs a dedup key so re-running the sync (or retrying
after a partial failure) doesn't insert the same event twice. The
tempting first idea is a hash/composite key of `(uid, event_type,
created_at)` — but **this collides on legitimate distinct events, and
would silently drop one of them.** Two concrete cases where this happens
in normal use, not just edge cases:

- `scroll_depth` fires at multiple thresholds (25%/50%/75%/100%) during a
  single visit. A fast scroll can cross two thresholds within the same
  second, producing two real `scroll_depth` events for the same `uid`
  with the same `created_at` (the schema's `created_at` is an ISO
  timestamp, not guaranteed sub-second precision).
- A double-fire on load (e.g. a `page_open` listener attached twice due
  to a bfcache restore, or a React-style re-render calling the handler
  twice) — if this happens to be treated as "expected duplicate" by
  content-hash dedup, it would also mask the same bug if it fires two
  *different* event types in the same tick that happen to share a
  timestamp, which the hash can't distinguish from one one real event.

For `page_open` a same-second duplicate might arguably be safe to
collapse, but for `scroll_depth` it is not — a dropped 50% event is lost
signal about how far someone actually scrolled, not a harmless duplicate.
Since the dedup mechanism can't tell these cases apart from content
alone, content-hashing is rejected outright rather than accepted with a
caveat.

**Decision: dedup on a monotonic identifier assigned at write time, not
on a hash of event content.** Concretely: the Apps Script `doPost`
handler appends each event as a new row, and the dedup key used by the
pull-sync step is that row's actual position in the Sheet (the row
number `appendRow` just wrote to, read back via
`sheet.getLastRow()` immediately after the append, or equivalently a
dedicated leftmost `event_id` column written by the script as
`lastRow + 1` at insert time). Since Apps Script appends are sequential
per Sheet, this number is unique and strictly increasing by construction
— it cannot collide regardless of how many events share a `uid`,
`event_type`, or `created_at`. The pull-sync step then simply tracks
"last synced row number" and pulls everything after it, which is also a
simpler sync query than any timestamp-based "give me everything since
X" approach (which has its own edge case: what if two events share the
exact boundary timestamp used for the cutoff?).

This does mean the dedup key is specific to the Sheet-backed approach —
if the project later migrates to the Cloudflare Workers + D1 fallback,
the equivalent would be D1's own auto-increment primary key on
`link_events`, same principle (assigned by the single writer at insert
time, never derived from event content).

## Recommendation

**Primary: (b) Google Apps Script + Google Sheet**, with pull-sync into
local `link_events`.

Reasoning: this is the only option that costs nothing, requires no new
account or platform, and matches a pattern you've already built and
trust elsewhere. At current and near-term lead volumes, its quota and
concurrency limits are not real constraints. It keeps the dashboard's
existing behavior intact (reads only from local SQLite; a sync step is
just another local write path, similar in spirit to how the scrape
pipeline already writes to `leads.db`). It's also the fastest to stand up,
which matters since the demo-side JS half is already unblocked and
waiting on somewhere to POST to.

**Fallback: (c) Cloudflare Workers + D1**, if/when any of these happen:
outgrowing Sheets' quotas or write-concurrency comfort zone, wanting real
SQL querying server-side instead of pull-and-filter-locally, or reaching
the point of building the multi-client product — at which point a real
database and a proper public API become worth the extra setup cost.
Supabase/Neon (option a) is not recommended as primary due to the
autosuspend behavior (Supabase) or as a fallback ahead of (c), since (c)
matches this project's SQLite-native style more closely and doesn't
introduce a second SQL dialect (Postgres) alongside the existing SQLite
codebase.

This also does not block resolving the separate open "deployment
decision" (a persistent host for the dashboard itself, noted in
DECISIONS.md) — if/when that lands, the pull-sync step could run as a
scheduled job on that same host instead of manually, but that's an
optimization on top of this plan, not a prerequisite for it.

## Not decided here (deferred to implementation time)

- Exact sync trigger (manual CLI command vs. a dashboard button vs. a
  scheduled task) — implementation detail once this direction is
  approved.
- Exact `link_events` row → local table column mapping, and the
  `event_id`/row-number column's exact name and placement in the Sheet —
  the dedup *approach* is decided above (monotonic row identifier, not a
  content hash), but wiring it into `storage.py` is explicitly out of
  scope for this pass per the constraints given.
