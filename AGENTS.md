# Working in this repository

Home Assistant custom integration for **YunExpress** parcel tracking.
Distributed via the Marketplace; not part of HA core. One carrier in the
[ha-parcel-integrations](https://github.com/ha-parcel-integrations) suite,
**generated from ha-carrier-template** — everything outside *Carrier-specific
notes* is suite-wide; when in doubt check the template or a sibling repo.
No DTO layer.

API mechanics — endpoints, parameters, status vocabularies — live in the
private `carrier-research/yunexpress/api/` and are **never** copied here.

## Shared conventions — fetch when relevant

Suite-wide rules live in
[`.github/CONVENTIONS.md`](https://github.com/ha-parcel-integrations/.github/blob/main/CONVENTIONS.md)
and are **not** repeated here. Don't fetch it every session — fetch it **before**
you act in one of these areas:

| Before you … | Fetch `CONVENTIONS.md` § |
|---|---|
| touch entities, sensors, config/options flow, coordinator, diagnostics, translations | *Home Assistant developer docs* (its table points on to the canonical HA page — don't rely on memory) |
| add/rename a parcel field, a `ParcelStatus`, or a bus event; change the sort/first-refresh; touch unmapped-status logging | *Parcel contract* — exact key set, units, sort, events + suppression; `test_parcels.py::test_normalize_publishes_exactly_the_canonical_keys` guards the key set |
| change which optional field this carrier populates vs. always returns `None` | Update `const.py`'s `CAPABILITIES` in the same commit — it feeds the comparison table on the docs site, so a field that starts (or stops) coming back non-null and isn't reflected there is a wrong claim on the website, not just a stale comment. If this carrier has more than one backend (a country-specific transport, not just a config option) with genuinely different field support, `CAPABILITIES` should be a `CAPABILITIES_BY_VARIANT` dict instead — one frozenset per backend, so a field only some backends populate doesn't get silently intersected away or overclaimed for the rest. A field you could not verify (no real parcel yet) goes in `PENDING_CAPABILITIES` instead of being left out — the site then says "awaiting data" rather than claiming the API never exposes it; move it into `CAPABILITIES` once confirmed |
| ship anything that rests on unconfirmed data | *Unconfirmed data* — one-shot WARNINGs for every guessed shape/code |
| consider "fixing" a lint/pattern the skill flags (poll interval, inline client, sync requests) | *Deliberate skill divergences* — likely intentional, don't re-flag |
| commit, bump, tag, release, or write release notes; add a feature without a test | *Workflow / Commits / Versioning / Testing* |

**Suite-wide tripwires, kept inline on purpose:**
- **First refresh in `__init__.py`, before `async_forward_entry_setups`** — from
  a forwarded platform HA can't catch `ConfigEntryNotReady` and half-sets-up the
  entry. Runtime-only; tests don't catch a regression.
- **Setup stale-entity sweep is scoped to `domain == "sensor"` and skips
  `non_parcel_unique_ids`** — else it deletes the refresh button / the
  summary+diagnostic sensors. Add a new non-parcel sensor's unique_id to the set.
- **Per-parcel sensors are removed by the summary sensor** via
  `entity_registry.async_remove` (self-removal races and leaves ghosts).
- **Events and `_known_state` are built from the unfiltered delivered list.**
  The "keep N days / N parcels" option only trims `coordinator.delivered`; a
  parcel it leaves out must still fire `_parcel_delivered`.
- **The pickup-point summaries are a pair.** A carrier that can deliver to a
  pickup point or locker exposes both `en_route_to_pickup_point` and
  `awaiting_pickup`, even before a real parcel has shown the status or flag
  (they read 0 until then; record it in `PENDING_*`). A carrier without pickup
  points exposes neither and keeps `pickup` constantly False.
  See *Parcel contract* in `CONVENTIONS.md`. Say "pickup point", not
  "ServicePoint"/"parcel shop"/"locker", for the generic concept; the
  example carrier demonstrates both canonical sensors.

## Carrier-specific notes

- **Code-based, number only, single hub.** No account surface exists, so
  there is no `--auth credentials` path to grow into; `single_config_entry`
  stays.
- **No outgoing support.** YunExpress is a consignment network for shops
  shipping from China; a consumer cannot hand it a parcel, so there is no
  outgoing direction to declare.
- **A `YT…` code is not proof of carrier.** Other networks issue the same
  shape, and the suite's no-regex rule (below) applies anyway. The guard is
  the not-found path: the client returns `None` for an unknown code, and the
  coordinator logs one WARNING per code saying it may belong to another
  carrier. The README states this as a standing limitation — keep it there.
- **The endpoint also matches shop order numbers, and that is accepted**
  (maintainer decision, 2026-11-09). A short or mistyped code can therefore
  return a stranger's real parcel instead of nothing. No length or prefix
  check is added in front of the query: the suite's no-regex rule stands, and
  a guessed guard would reject valid codes while still not making the
  endpoint selective. Do not "fix" this by adding validation.
  It has a second consequence: a user who tracks both the order number and
  the waybill is tracking **one** parcel twice. `_async_poll` publishes it
  once, keyed on its own number, because two entities with the same
  `unique_id` make Home Assistant drop one of them — while the
  skip-once-delivered list still covers both codes, or the unpublished one
  would be refetched for ever.
- **The portal rate-limits by refusing everything for a while.** Burst
  traffic earned about an hour in which every request failed, including the
  path that had just worked, recovering on its own (seen 2026-11-10). So a
  sustained failure on a path that worked earlier is the caller's fault, not
  a broken request: never answer one by changing how the client asks, or by
  retrying harder. Never go looking for the ceiling either — probing it
  means generating exactly that traffic, against a rule nobody publishes
  and that can change.
- **One request per code, and deliberately not batched** (maintainer
  decision, 2026-11-14). The endpoint can answer for several codes at once,
  but this repo keeps the per-code request so the per-code response stays
  the thing the mapping is written against. Do not "optimise" this into a
  batch without asking; if it is ever reconsidered, read the response-shape
  traps in `carrier-research/` first — results do not come back one-per-code.
- **The codes are fetched one at a time, with a pause between them.**
  Keeping one request per code means the poll's cost grows with the number of
  tracked parcels, so sending them together would be a burst of exactly the
  shape that earns the refusal above. `_async_poll` therefore awaits them in
  sequence, `REQUEST_SPACING_SECONDS` apart, and a cycle is allowed to take
  `parcel_count ×` that — including the first refresh at setup, so a user
  with many parcels may see Home Assistant's "setup is taking over 10
  seconds" notice. That is the trade, not a regression. A rejection or a 429
  breaks the loop: both answer for every code alike, so the codes left would
  only add refused requests to a portal that has already said no.
- **The client resets its own state on this host before each setup call.**
  Home Assistant's `aiohttp` session is shared across integrations and keeps
  a cookie jar, so it helpfully replays state from the previous poll — which
  is the one thing that makes the next call unanswerable. Dropping it first
  is not redundant with the client's cache: the cache avoids a round trip,
  this makes the round trip answerable. Without it, every poll after the
  first failed once the cached copy aged out (seen live 2026-11-10, about 19
  minutes after a working first poll). Why it has to be that way is in
  `carrier-research/yunexpress/api/`, not here.
- **Request rejection fails the whole poll.** `YunExpressRejectedError` from
  any code raises `UpdateFailed` before per-parcel handling — every code uses
  the same request recipe, so one parcel is never blamed. Nothing about the
  request recipe may reach config data, diagnostics, logs, fixtures, README,
  comments or commit messages.
- **Status is YunExpress's code first, wording second** (#3). `delivered` and
  `returned` follow the numeric code alone, so a local carrier with unknown
  wording can still finish a parcel. For every other code the newest event's
  sentence decides when it is mapped: the code cannot tell a pickup point
  from a flight, and an alert was seen on a routine customs inspection. The
  sentence is matched whole (casefold, whitespace-collapsed), never by
  substring, because hand-over sentences say "delivered"/"accepted" too.
  With an unmapped sentence, an alert reads `problem`; otherwise the newest
  recognised history event counts (never an older `delivered`), and the
  "Out for Delivery" stage may only move it forward — that stage was seen on
  a parcel already waiting at a pickup point. Only the delivered, one transit
  and one alert code were seen live; the rest follow the portal's own labels.
- **The sentence list is no longer grown on purpose.** An unmapped sentence
  logs at `DEBUG` and asks for nothing. Accepted cost: an unknown pickup
  wording reads as in transit or out for delivery.
- **Event clocks are read in HA's default zone.** Event times carry no offset
  and the timeline spans two countries, so `history[].timestamp` and
  `delivered_at` are read in Home Assistant's default zone and published as
  ISO with that offset; history keeps the carrier's order (never re-sorted).
  The zone label beside the latest event is not applied.
- **`raw.last_mile`** is the only addition to the carrier's record: the
  local carrier's name and link pulled out of an HTML fragment as plain text.
  The markup itself stays in `raw` untouched (raw is never trimmed) and is
  redacted, together with every parcel number, in diagnostics.
- **`None` on purpose:** `sender`, `receiver`, `dimensions`, `pickup_point`
  (the field exists but has only ever been seen empty, and the one place a
  locker's name could be read from is a single unconfirmed parcel — so it is
  in `PENDING_CAPABILITIES`, not left out), `planned_from`/`planned_to`
  (the estimate fields
  have never been seen filled — `delivery_window` is in
  `PENDING_CAPABILITIES`, and a filled one logs a one-shot WARNING with the
  field names only). Weight `0` is a placeholder and becomes `None`.
- **Pickup sensors:** both `en_route_to_pickup_point` and `awaiting_pickup`
  exist. No parcel has shown a pickup route before arrival, so
  `en_route_to_pickup_point` reads 0 until one does; `pickup` is then true only
  once an event has mapped to `at_pickup_point` (sticky after collection), and
  `pickup_point` stays `None` (pending).
- **Contract divergence, event clocks:** the contract says to read a naive
  time in the carrier's zone; here no single zone is right, so Home
  Assistant's default zone stands in and the offset may not match the real
  place of each step.
- **Hand-off to the local carrier's integration** (#6, maintainer decision:
  "the same as Amazon"; `handoff.py`). On by default (`CONF_HAND_OFF`, in
  Settings). The code handed over is `TrackInfo.TrackingNumber`, the target
  domain follows from the host of `raw.last_mile.url` via `HAND_OFF_HOSTS`
  (host or a subdomain of it), never from the partner's name, which is often
  missing. Every host in the table was seen on a real parcel, plus
  `gofoexpress.nl` from the issue; an unknown host warns once, the host only.
  A handed-off code stays in the options but is neither fetched nor shown
  (`async_skipped`), and is forgotten when untracked or when the option is
  turned off, which shows it here again; nothing is ever untracked at the
  carrier, and a handed-off code is never looked at again here, so a parcel
  removed at the carrier stays hidden here too (README says how to get it
  back). Turning the option off re-shows the parcels with a `registered`
  event each, like ha-amazon, and clears every carrier Repair issue, since
  the issue offers that as the way out. The startup refresh uses
  `async_at_started`, not `bus.async_listen_once` (unsubscribing a fired
  one-time listener logs an error on reload). The parcel is hidden only once
  the carrier accepted it; a refusal
  warns once and is retried after a reload. Delivered parcels are never
  handed off. bpost is handed off even when it only carries the parcel to
  another country's post (seen for Finland): maintainer decision, the
  carrier decides what it can track. Repair issue, `HAND_OFF_WITHOUT_ISSUE`
  and `HAND_OFF_COVERED_BY` follow ha-amazon's rules. The gate is
  `CoreState.running`; setup during startup asks for one refresh on
  `EVENT_HOMEASSISTANT_STARTED`, or the hand-off would wait for the next poll.
- **Six sentences are deliberately not mapped:** a proof-of-delivery notice
  that also follows a refusal, a vehicle load that is either line-haul or the
  delivery van, an exception that is over, a notification of the carrier's own
  that says nothing about the parcel, and two task lines. Do not map them.
- **Unconfirmed-data WARNINGs:** an unknown status code, an unknown
  `AdditionalNotes` layout (labels only, never values), a populated estimate
  field, and the per-code not-found line.

## Options and reloads

For code-based carriers, the options flow starts with exactly `Parcels` and
`Settings` — or, where the carrier supports outgoing parcels, `Incoming
parcels` / `Outgoing parcels` / `Settings` (see the next section).
`Parcels` is one editable multi-code list; `Settings` is
a flat form — some carriers use one sectioned form
(`data_entry_flow.section`) instead; both are generator variants, not carrier
decisions. Changes apply without a restart. Two models, **do not mix them**:
- **Account-less carriers** (the default, and the `--auth byo-key` build) apply
  changes live: an update listener calls `async_request_refresh()`, so
  added/removed parcel sensors appear immediately (this is also the resume
  path after polling has fully suspended — see "Dynamic polling" below).
- **Account-based carriers** make the options flow an `OptionsFlowWithReload`
  and register **no** update listener (the two may not be combined). Never call
  `async_schedule_reload` from the submit instead: that reload starts before the
  new options are saved, so anything read from `entry.options` at setup keeps
  the old value.

**`_async_options_updated` compares `entry.options` against the snapshot on
`runtime_data` before refreshing — don't drop that.** HA notifies an update
listener on *every* `async_update_entry`, not just an options edit, so the
moment this carrier's coordinator persists anything onto the entry (a rotated
token, a learned identifier) an unconditional refresh turns that write into a
poll — on the write's cadence, and straight past the "Enable polling for
updates" system option, which only gates the coordinator's *scheduled*
refresh. That is a reported bug elsewhere in the suite, not a theoretical
one: a ten-minute token renewal kept polling an entry whose owner had
switched polling off.

## Auth models

Three `--auth` builds, one axis: **what the config flow asks for and
validates**, not how tracking works. `none` and `byo-key` both key tracking on
codes the user types in (`Parcels`/`Settings` options, `track_parcel` /
`untrack_parcel` services, the account-less coordinator and its full-stop /
delivered-skip behaviour below) — `byo-key` only adds a required key field
validated against the carrier's **official** API at setup, `CONF_API_KEY` in
`entry.data`, and a reauth flow for when the key is rotated or revoked outside
Home Assistant (`YunExpressAuthError` from any per-parcel fetch raises
`ConfigEntryAuthFailed` for the whole poll — one credential covers every
tracked code, so a rejected key is never treated as one parcel's problem).
`credentials` is the only one that changes the *tracking* model too (an
account feed, not user-entered codes) — see the split above.

Reach for `byo-key` only when carrier-research has already established that
the carrier's *unauthenticated/consumer* surface is unusable (bot-walled,
requires a session a script can't hold) and that the *official* developer key
is reachable by a private individual — `key_access: consumer` in the research
doc's front matter, not `business`. A `business`-gated key is a wall, not a
BYO key, whatever the portal's own copy claims (see
`carrier-research/AGENTS.md`'s "Standing rulings").

## Incoming and outgoing parcels

**Add outgoing support whenever the carrier lets a consumer send a parcel** —
a C2C shipment, a locker drop-off, a marketplace or returns label. It is not
an optional extra to bolt on later: without it a parcel the user sent counts
towards `incoming_active` and sits on their dashboard next to the ones they
are waiting for. A carrier that genuinely has no consumer-sending surface is
exempt — say so in *Carrier-specific notes* so the gap reads as a decision.

Where the direction comes from has exactly two answers, and which one applies
follows from the carrier, not from taste:

- **Account-based** — the account feed distinguishes them, so derive it and
  never ask the user. A shipment matching neither side logs a one-shot
  warning and defaults to incoming rather than disappearing from every list.
  That is either one call split on a direction field, or a separate "sent"
  endpoint.
- **Account-less** — the payload cannot reveal it (the user's own parcel and
  a stranger's look alike, and there is no account identity to compare a
  party against), so the **user declares it per parcel**: two menu entries in
  the options flow, each the same multi-code list, plus a `direction` field on
  `track_parcel`. Store it as `CONF_DIRECTION` on the `CONF_PARCELS` dicts,
  defaulting to incoming, so entries written before the option existed need no
  migration. Re-filing a code under the other direction moves it instead of
  erroring — that is the correction path.
  **Never infer direction from free-text event wording**: a handover sentence
  that happens to name the drop-off point is not a structured field, says
  nothing before handover, and silently ties the split to one locale.

Above that split the shape is identical either way, and is suite-wide:
`coordinator.outgoing` / `coordinator.delivered_outgoing` alongside `data` /
`delivered`; `outgoing_parcels` + `outgoing_delivered_parcels` summary
sensors (their unique_ids belong in `non_parcel_unique_ids`); per-parcel
sensors spawned for **both** directions; the
`<domain>_outgoing_parcel_status_changed` / `_outgoing_parcel_delivered`
event pair, with **no** `registered` and no delivery-time event for outgoing;
`awaiting_pickup`, `next_delivery` and the calendar staying incoming-only;
and both new lists in `diagnostics.py`. The aggregator needs no change — it
buckets on the sensor suffix and the event prefix. Also set
`directions: incoming+outgoing` for the carrier in the docs site's
`data/carriers.yml`.

## Parcel contract: window, pickup and the sensors

The rules for when each parcel field is filled or emptied are in the suite's
`PARCEL_CONTRACT.md`. `parcels.py` carries three helpers that keep a
normaliser to them, and `tests/test_contract.py` runs the contract's checks
over every normalised sample; add a sample there when a new shape appears.

- `planned_window(start, end, *, zone)` builds `planned_from` / `planned_to`:
  a window keeps both ends, one moment with a time ends at `23:59:59` the same
  day, a date is `00:00:00`–`23:59:59`, two dates span first to last day.
  `zone` is the carrier's own zone for naive times and bare dates.
- `planned_for_status(status, planned_from, planned_to)` empties the window at
  `at_pickup_point`, `returning` and `delivered`.
- `is_pickup(route_flag, status, event_statuses)` stays `True` once a parcel
  has reached a pickup point, so a collected parcel keeps `pickup`.

`delivered` is `status is DELIVERED`, plus `RETURNING` only when the carrier
reports the parcel back at the sender. An explicit delivered signal from the
carrier (flag, timestamp or status) maps to `DELIVERED` even over
`AT_PICKUP_POINT`, because a collected parcel is delivered (a signal that
already fires on drop-off at the point does not count); on a `RETURNING`
parcel it counts only as evidence of delivery at the sender. `next_delivery` skips a parcel whose
window has ended, and `en_route_to_pickup_point` leaves out `returning`.

## Calendar: whole days are all-day events

`calendar.py` turns a `00:00:00`–`23:59:59` window (one day or several) into an
all-day event on dates, the end date being the day after the last day, as
Home Assistant expects. It checks the window's own offset first (a carrier's
local or naive wall clock), then Home Assistant's zone (a window sent in UTC).
Any other window, including a moment stretched to `23:59:59`, stays timed, and
a moment without an end still gets one hour. Once an event can be on dates,
compare it through `start_datetime_local` / `end_datetime_local`, never
`start` / `end`: a date does not compare with a datetime.

The event title is `contents`, else `sender`, else the barcode fallback.

## Tracking-code validation

In code-based carriers (account-based sources have no code entry),
`valid_tracking_code` in `config_flow.py` accepts every non-empty code — no
format regex. This is a suite-wide convention, not a per-carrier TODO: real
tracking-number formats vary too much across carriers, and are often not
fully confirmed even for this one, to gate on a guessed shape. A too-strict
regex risks rejecting a genuinely valid code; an actually-bad code just comes
back "not found" on the next poll, which is a far cheaper failure mode. Do
not add one back in, even once the format is confirmed.

## Dynamic polling

There is no user-facing polling interval — this is a deliberate suite-wide
choice, not a gap. `coordinator.py`'s `_hottest_tier_minutes` /
`_next_update_interval` recompute `update_interval` at the end of every
refresh. The reference carrier in `ha-carrier-template` (its `coordinator.py`)
is the canonical implementation every carrier mirrors; the design rationale (quiet window, tiers, stagger,
backoff, delivered-skip) is spelled out below.

- **Quiet window:** no polling 00:00–06:00 local time, except two daily
  anchors (~00:00 and ~06:00) for overnight / end-of-day catch-up.
- **Tiers while polling:** *hot* (15 min) when a tracked, not-yet-delivered
  parcel is `out_for_delivery` within an hour of its `planned_from` (or has no
  `planned_from` at all); *mid* (45 min) for anything else still in flight —
  `problem`/`returning` included, deliberately not hot. Account-based carriers
  never fully stop even with nothing hot or in transit: the mid-tier poll is
  also how a new shipment gets discovered.
- **Full stop (account-less carriers only):** `update_interval = None` when
  nothing is tracked or every tracked parcel is delivered. Resumes the moment
  a parcel is added back, via the options-flow refresh above.
- **Failed polls:** `_async_update_data` wraps `_async_poll` and recomputes `update_interval` on any failure (never to `None`, falling back to the mid tier), so a failure after the overnight poll retries at the daytime cadence instead of waiting out the quiet window.
- **Stagger:** a small, stable per-install offset (hash of the config entry
  id) is added to every computed interval so installs don't all hit an anchor
  or tier boundary at the same second.
- **429 backoff:** a 429 anywhere in a poll raises `UpdateFailed` with
  `retry_after` — the carrier's own `Retry-After` header if present, otherwise
  an exponential backoff tracked per-coordinator. `api.py`'s
  `…ApiError.status_code` / `.retry_after` carry this from the HTTP layer.
- **Delivered codes are skipped from the fetch (account-less carriers only):**
  once a tracking code's payload comes back `delivered`, `coordinator.py`
  excludes it from the next cycle's fetch — its payload can never change
  again. `self._delivered_codes` (keyed on the tracking code, not the barcode)
  is rebuilt from each cycle's results and intersected with the tracked set on
  untrack. The code stays in the options list, keeps its sensor and its
  cached payload, and still shows under the retention window — it just costs
  no more requests. `coordinator.delivered_codes` surfaces the count in
  diagnostics. Account-based carriers have nothing to skip here — one account
  call already returns everything, so they either have no `delivered_codes` or
  it is always empty.

A carrier that genuinely throttles or soft-bans traffic harder than the 429
backoff handles is a documented, local divergence from this in that one
repo's own `AGENTS.md` — not a generator flag.

## Module layout

| File | Carrier-specific? |
|---|---|
| `api.py` (HTTP client, error types; `account/` and `tracking/` packages instead when a repo has two sources) | **yes** |
| `const.py` (domain, URLs, `ParcelStatus`, option keys) | partly (URLs) |
| `parcels.py` (status map, `normalize_parcel`, history, sort, filters — pure, no I/O) | partly (the status map, `normalize_parcel`) |
| `coordinator.py` (fetch, cache, event firing) | mostly not |
| `config_flow.py` | partly (code validation; key/credential validation on `--auth byo-key`/`credentials`) |
| `sensor.py` / `button.py` / `calendar.py` / `device_trigger.py` | no |
| `device.py` (shared device-info helper) | no |
| `diagnostics.py` | partly (`TO_REDACT`) |
| `contents.py` (`clean_contents`, `join_contents`, `normalize_code`, `ContentsStore`) | no — identical in every carrier |
| `services.py` (`track_parcel` / `untrack_parcel`, account-less only; `update_contents` in every build) | no |
| `handoff.py` (hand-off to the local carrier's integration: service calls, remembered codes in a per-entry `Store`, Repair issues; the tables live in `const.py`) | **yes** |

`parcels.py` is deliberately free of I/O and HA objects so the per-carrier part
stays unit-testable without Home Assistant. Config: `ConfigEntry.runtime_data`
(typed, no `hass.data`), `PARALLEL_UPDATES = 0`, coordinator takes
`config_entry=entry`. `aiohttp.ClientError` is caught **per code** in the fetch
loop (one bad parcel doesn't fail the poll) but **not** around the whole update
(the coordinator wraps that). Entities: `has_entity_name` + `translation_key`,
`icons.json`, translated units, `_attr_attribution`, `_unrecorded_attributes` on
anything with a parcel list or `raw`. Over-redact diagnostics — they get pasted
into public issues.

## Parcel contents

`contents` is a short string describing what is in the parcel, right after
`receiver` in every normaliser, `None` when unknown, never `""`. Three rules:

- **Precedence**: user > carrier > `None`. The user's value (set with
  `update_contents`, or the optional `contents` field on `track_parcel`) beats a
  label the user gave the parcel in the carrier's own account, which beats the
  carrier's own item text. `normalize_parcel` stays pure and fills only the last
  two, through `clean_contents` / `join_contents`; the coordinator overlays the
  user's value straight after normalising, before sorting, events and the
  delivered split, keyed on the code the parcel was requested with (the barcode
  on an account feed).
- **A change never polls the carrier.** The coordinator keeps
  `_parcel_codes` (`id(parcel)` -> that key) and `_carrier_contents`
  (`id(parcel)` -> what the carrier itself said, taken before the overlay), both
  rebuilt every poll. `async_reapply_contents()` is a sync callback: it resets
  `contents` to the carrier's value on every parcel in every list the coordinator
  publishes (`data`, `delivered`, and `outgoing` / `delivered_outgoing` where the
  carrier has them), overlays the store again and calls
  `async_update_listeners()` once. `update_contents` and the already-tracked
  branch of `track_parcel` call it, without `await`, only when the store reports
  a change. A carrier that fills `contents` itself must keep that value
  surviving a cleared user value; a newly tracked code still refreshes through
  the options listener.
- **Several accounts** (credentials build): `update_contents` stores in, and
  re-applies on, every loaded entry whose `coordinator.known_codes` holds the
  code; none knows it and more than one is loaded raises, unless
  `config_entry_id` names the entry.
- **Storage** is one `Store` per config entry (`ContentsStore`, key
  `<domain>.contents.<entry_id>`, 200 codes, oldest dropped first). Nothing goes
  into `options`, so the options flow, its reload and any migration are never
  involved. `untrack_parcel` drops a code's value, `async_remove_entry` the file.
- **Capability**: declare `"contents"` in `CAPABILITIES` only where the carrier
  itself fills it (a user label counts); user-supplied text alone is not one.
  A carrier's generic text ("Consumer goods") maps to `None`: pass a
  `CONTENTS_FILLER` frozenset of casefolded strings to `clean_contents` rather
  than filtering by hand. The carrier's own field stays untouched in `raw`.

`contents` is free text about what someone bought: it is in `TO_REDACT`, and no
test or fixture carries a real value. A change to `contents` alone fires no
event.

## Running tests

```
python -m pytest tests/ --cov=custom_components.yunexpress
```

Coverage must stay **above 95%** (silver `test-coverage` rule). Run before
committing. A code change updates the README + this file + `docs/` in the same
commit; the API reference lives in your own private research notes, never in
this repo.
