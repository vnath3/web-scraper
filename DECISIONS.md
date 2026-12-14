# Design Decisions

Add a new entry here any time a design choice is made or reversed — this
file exists so future sessions don't accidentally undo a deliberate
decision.

## Google Places API (New) over scraping Google Maps/Search directly

We chose the official Places API (New) over scraping Google Maps or Search
results pages because ToS compliance, reliability, and cost are all better
at this project's volume. Direct scraping of Google's own properties is
fragile (layout changes, JS rendering, CAPTCHAs) and carries real ban risk
for the scraping IP/account. The API's cost is near-zero at the volumes
this project runs, so there was no cost incentive to take on that risk.

## Qualifying filter is (business_status == OPERATIONAL AND phone exists), NOT "has no website"

Website presence was originally considered as a qualifying filter and was
rejected. It's a weak proxy for lead quality — a business with a bad
website can be an easier close than one with none at all, and excluding
businesses that already have a website would have thrown away good leads
for the wrong reason. Website presence is instead used as a data field
that drives `segment_tag` (pitch-angle selection: `no_digital_presence`,
`reputation_angle`, `visibility_angle`, `general_outreach`), not as a
gate on whether a lead is stored at all.

## Enrichment (JustDial/IndiaMART) runs ONLY on no_digital_presence leads

The directory scrape has no ToS protection and no API stability guarantee,
so its use is deliberately narrow. It only runs against leads already
tagged `no_digital_presence` — not the full lead set — because the
cost/fragility of an unofficial scrape is only worth paying where it adds
real signal: confirming or strengthening the "no digital presence"
segment by checking whether a directory listing exists that Places
missed. Running it against every lead would multiply the fragile-scrape
risk for no corresponding gain.

## Field masks are locked to Essentials/Pro tier fields

Places API field masks (`places.id,places.displayName,...` for Text
Search; `id,displayName,nationalPhoneNumber,...` for Place Details) never
request rating/reviews/atmosphere fields by default. Adding those fields
silently upgrades the billing tier for that call — a mistake here is a
billing mistake, not just a data mistake, so this boundary is treated as
a hard constraint rather than a preference.

## radius_meters is enforced around each sub-area's own centre

Naming a sub-area in the query is only a hint to Google: an early run for
one side of the city came back with mostly city-centre businesses. Each
sub-area is therefore located first (one extra Text Search call, same
billing tier), the search is restricted to a box around that point, and
results in the box's corners are dropped by distance. This happens before
Place Details, so out-of-area places don't use budget.

The centre is looked up rather than stored in config so adding a vertical
still only needs sub-area names. The run prints the place and coordinates
it matched, so a wrong match is visible. A sub-area Google can't find is
skipped and not marked as scraped.

## scraped_subareas tracking prevents re-spending budget on already-scraped areas

Without this, every `run` would re-query every sub-area from scratch,
burning API budget on data that hasn't changed. `scraped_subareas` records
`(category, sub_area, last_scraped_at)` so a normal run skips sub-areas
it's already covered. `--force-rescrape` exists as a deliberate override
for periodic refresh (e.g. checking whether closed businesses reopened or
new ones appeared) — it is explicitly opt-in, not the default behavior,
because the default should protect the budget.

## Category/location/sub_area are 100% config-driven, never hardcoded in .py files

This is what makes adding a new vertical (clinic, wholesaler, etc.) a
config change instead of a code change. `scripts/verify_no_hardcoding.py`
exists specifically to catch regressions on this constraint — any future
code that special-cases a specific category or location string breaks the
premise that this is a generic, multi-vertical tool.

## API budget enforcement is an in-app safety net in addition to GCP-side quotas

`api_call_log` + `api_budget.max_calls_per_month` exist even though GCP
lets you set budget alerts, because GCP budget alerts are notify-only —
they tell you after the fact, they don't stop a run mid-flight. The
in-app check stops a `run` before it exceeds the configured monthly
ceiling, which GCP's alerting does not do by default.

## niche_tag is a two-tier classification: Google types first, keyword fallback second

`niche_tag` exists to split a vertical into sub-niches (e.g. clinic into
dental/dermatology/physiotherapy/etc.) without spending extra API calls or
adding a new scrape. It's derived in `leadgen/niche.py`'s
`assign_niche_tag`, checked in priority order: (1) Google's `types` /
`primaryType` fields, matched against a conservative, hand-verified map
of known Google Place types per niche; (2) if that doesn't match,
case-insensitive keyword matching against the lead's `name`, using
per-vertical keyword lists tuned to common Indian business-naming
conventions (`niche_keywords` in each vertical's config). The function
returns which tier produced the match so a wrong-looking `niche_tag` is
traceable rather than opaque.

This was deliberately built as two tiers rather than keyword-only because
Google's own classification is authoritative when available — but real
backfill testing against existing wholesaler/clinic leads showed most
niches (especially wholesaler subtypes) have no distinct Google type at
all, so keyword matching against `name` does most of the actual
classification work in practice. Google types were only added to the
Place Details field mask (`types`, `primaryType`) after confirming this
doesn't push the call to a higher Places API billing tier — the mask
already requests higher-tier fields (`nationalPhoneNumber`, `rating`,
etc.), and Essentials-tier fields added to a call that already includes
higher-tier fields don't raise the cost of that call.

`niche_tag` is only populated for new leads going forward from the scrape
pipeline. Existing leads were backfilled via
`scripts/backfill_niche_tags.py`, which can only use the keyword tier
(pre-existing rows have no `google_types` captured) — expect a meaningful
share of older rows to land on `unspecified` where the business name alone
doesn't signal a sub-niche (e.g. a clinic named only after its owner).

## notes/follow_up_date are a minimal outcome-tracking layer, explicitly scoped below a full CRM

`leads.notes` and `leads.follow_up_date` exist to answer "what do I call
today?" directly in the dashboard, without standing up a CRM. This was
deliberately kept minimal:

- `notes` is a single free-form text field, overwritten on each save —
  not a multi-entry contact-history log. Deferred.
- `follow_up_date` is a single next-contact date, not a task/reminder
  system. The "Due for follow-up" sidebar filter is a pull (you open the
  dashboard and check), not a push — no notifications, no alerts.
- No automated reminders, no task board, no per-contact-attempt history.

If a full CRM is ever justified later, those three are the concrete
deferred items (also listed in [ROADMAP.md](ROADMAP.md)) — this decision
exists so a future session doesn't read "add contact history" as an
oversight and quietly bolt it onto these two columns. That's a different,
larger feature, not an extension of this one.

## Outreach builds links for manual WhatsApp sending — it never sends

`main.py outreach` turns `new` leads into personalised flowgridlabs.com
demo links (`/demos/<demo>/?name=<business>&ref=outreach-<demo>`) and
prefilled `wa.me` messages, written to a local HTML page + CSV. A person
taps and sends each one.

- **No automated sending.** Bulk unsolicited WhatsApp gets numbers
  reported and banned, and the WhatsApp Business API requires opt-in
  templates for first contact. One-tap manual sending keeps a human
  reviewing every message and keeps the number healthy. Each message
  carries a "reply STOP" opt-out.
- **`--segment` is an outreach choice, not a qualifying filter.** The
  qualifying filter stays phone + operational status (see above).
  Choosing to message `no_digital_presence` leads first is a sales
  priority on already-qualified leads, so it lives on the outreach
  command, not in `filters.py`.
- **Vertical → demo mapping is config** (`outreach.demo` in each
  sources yaml; message text in `config/outreach.yaml`) so no category
  strings enter `.py` files. Verticals without a matching demo simply
  have no `outreach` block, and the command says so.
- **`--mark-contacted` only touches `status = new` rows** and sets
  `follow_up_date`, reusing the existing minimal outcome-tracking
  columns — no new tables or columns.
- **Output folder is git-ignored** — it holds prospects' phone numbers.


## Engagement events live in a separate `link_events` table, keyed to leads by uid = place_id

Demo-link engagement (opens, scroll depth, time-on-page, section views) is
stored in its own `link_events` table, not as columns on `leads`. A lead
has many events over time (multiple visits, multiple sections per visit),
so it's a one-to-many relationship — the same shape as `api_call_log` and
`scraped_subareas`, which are already separate tables rather than columns
on `leads`. Flattening events onto the `leads` row (e.g. a `last_opened_at`
column) would throw away the per-event detail that makes intent scoring
possible, so the raw events are kept and any per-lead summary (an
engagement score, a "last seen") is *derived* from them, not stored in
place of them.

The join key is `uid`, which is deliberately the lead's existing
`place_id` — no new identity system is introduced. Every demo link carries
`?uid={place_id}`, so an incoming event maps one-to-one back to a lead
already in the database. This is why v1 needs no new lead-identity work:
the identifier already exists from the scrape.

## Engagement tracking is v1 single-tenant (our own leads only), but the schema is multi-tenant-aware from day one

v1 tracks only our own outreach — links we send to leads we scraped. It is
explicitly not a multi-client product yet. However, the `link_events`
table carries a `tenant_id` column from the start, defaulted to a single
constant (e.g. `"self"`) for all v1 rows. This costs nothing now and means
that if we later replicate this for a client (their own site, their own
visitors), it's a matter of writing rows under a different `tenant_id` and
filtering by it — not a schema migration or a rewrite. This mirrors the
existing project principle of paying a tiny cost now to keep a future
option open cheaply (the same reasoning behind config-driven verticals:
generality is cheap if designed in, expensive if retrofitted).

We are NOT building tenant isolation, per-tenant auth, or a client-facing
view in v1 — only leaving the column in place. Those are deferred (see
ROADMAP.md). The decision here is narrow: don't hardcode single-tenancy
into the schema in a way that would force a migration later.

## Traffic source is captured as an explicit `src` link param, with referrer as fallback attribution

Each demo link carries an explicit `?src=` tag identifying the channel it
was sent through (`whatsapp`, `gmb`, `insta`, etc.). This is the primary
attribution signal because it's unambiguous — we set it when we generate
the link. Where `src` is absent (someone typed the URL, or a channel we
didn't tag), attribution falls back to deriving a source from the
browser's `document.referrer` (search engine referrer — `organic`, no
referrer — `direct`). This two-tier approach (explicit tag first, referrer
fallback second) is deliberately the same shape as `niche_tag`'s
"authoritative signal first, inferred fallback second" pattern, for the
same reason: the explicit signal is trustworthy when present, and the
inferred one covers the rest rather than leaving it blank.

This is what lets the same event data answer "which of MY channels is
working" (via `src`) — the segregation of google / direct / organic /
message traffic is derived from `src` + `referrer` together, not from any
single field.

## The event-capture endpoint requires a persistent host — this couples engagement tracking to the deployment decision

Netlify (where the demo sites are hosted) serves static files and cannot
persist incoming event data — it has no long-running process and no
persistent store. Capturing events therefore requires an endpoint that
runs somewhere persistent and writes to the leads database. This is the
same persistent-host requirement the Streamlit dashboard has, and the same
requirement the (still open) deployment decision is about. These are not
three separate hosting problems — the tracker endpoint and the dashboard
can and should share one persistent host with access to `data/leads.db`.
Engagement tracking cannot ship its storage half until that host exists;
the demo-side event-firing (the browser JS) can be built independently and
simply has nowhere to POST until then.

## Consent / DPDP is a gating item before scaling engagement tracking, not a v1 blocker for our own use

Tracking individual behavior and tying it to an identity is regulated
under India's DPDP Act — a different and stricter regime than scraping
public business listings. For v1 (our own outreach, internal use, low
volume, playground stage) this is acceptable to build and test. But it is
explicitly flagged as a gating item before (a) scaling volume and
especially (b) offering the multi-client product, where a consenting
site-visitor model with a visible notice is the defensible design. This
sits in the same category as the already-noted TRAI/DND and DLT/SMS risks:
known, deferred, must-resolve-before-scale — not a reason to avoid the
playground build, but not something to quietly skip either.

## WhatsApp outreach uses wa.me click-to-chat links, not WhatsApp Web automation or the Business API

The "Send WhatsApp" dashboard action generates a `https://wa.me/{phone}?text=...`
link and nothing more — clicking it opens WhatsApp with the message
pre-filled, and the user still has to review and press send. Two more
capable-looking alternatives were rejected:

- **WhatsApp Web automation** (driving whatsapp.web via a browser
  automation tool to actually click send) was rejected because it runs
  through the operator's real personal/business WhatsApp number over an
  unofficial, ToS-violating path — the ban risk lands on that real number,
  not on some disposable resource. That risk is not worth the marginal
  convenience of skipping one click.
- **The WhatsApp Business API** was rejected for now because it requires
  DLT registration, Meta template pre-approval for every message shape,
  and a per-message cost — a real onboarding and compliance lift that
  isn't justified for manually-reviewed, low-volume outreach. It remains
  worth revisiting if this ever becomes a managed-outreach product
  (send-on-someone's-behalf, at volume) rather than a personal-use tool —
  tracked in ROADMAP.md as a deferred item, not ruled out permanently.

wa.me was chosen because it needs no account setup, no approval process,
and no API key, and it keeps a human in the loop on every message sent —
consistent with this project's existing posture on outbound contact (no
auto-dialing, no bulk SMS blast, manual review at the point of contact).

## Outreach message templates are per-segment_tag, in their own config file

`config/message_templates.yaml` holds one message template per
`segment_tag` (`no_digital_presence`, `reputation_angle`,
`visibility_angle`, `general_outreach`), not hardcoded in `leadgen/messaging.py`.
This follows the same principle as `niche_keywords` living in each
vertical's config rather than in code: message wording is exactly the
kind of thing that gets tuned repeatedly based on what's actually landing
replies, and that iteration shouldn't require touching Python. `segment_tag`
was already the pitch-angle signal computed by the filter layer (see the
qualifying-filter decision above) — reusing it here as the template key
means outreach copy is automatically matched to the reason a lead was
segmented that way, with no new classification logic.

A missing or unrecognized `segment_tag` falls back to the
`general_outreach` template, and a lead with no name on file has the name
dropped from the greeting rather than rendering "Namaste None" — both
handled in `leadgen/messaging.py`'s `build_message`, not by requiring
every template author to guard for it.

## Directional zones are one config file per zone, using the same category

A vertical can be split into `core`/`north`/`south`/`east`/`west` with one
config per zone and an optional `zone` field. This lets a city be scraped
in affordable pieces. `zone` is a label: the search is still driven by
`sub_areas`. All zones of a vertical keep the same `category`, so
`scraped_subareas` and the dashboard treat them as one vertical. Each
sub-area must therefore belong to only one zone — the second zone to list
it would skip it. `tests/test_zones.py` checks this.

## The online leads page is one encrypted file, with no database

`leadgen/leads_page.py` puts every lead inside a single static page and
uploads it to its own Netlify site after each scrape. An online database
with an API and login was considered and rejected: for one user it adds
three things to run in exchange for syncing status back.

- **Encrypted, not just unlisted.** The page has a public address and holds
  phone numbers, so leads are AES-256-GCM encrypted with a key derived from
  `LEADS_PAGE_PASSWORD`. The file can be downloaded and guessed at offline,
  which is why short passwords are refused.
- **Fixed salt per site.** A phone keeps the derived key, not the password.
  A new salt each time would ask for the password after every scrape.
- **Never committed.** The repo is public, so the page is uploaded directly
  and its address lives in `.env`.
- **Accepted cost:** status and notes set on the phone don't sync back.
