# YunExpress Parcel Tracker

<!-- ha-marketplace:exclude-start -->
[![Release](https://img.shields.io/github/v/release/ha-parcel-integrations/ha-yunexpress.svg)](https://github.com/ha-parcel-integrations/ha-yunexpress/releases)
[![Downloads](https://img.shields.io/github/downloads/ha-parcel-integrations/ha-yunexpress/total.svg)](https://github.com/ha-parcel-integrations/ha-yunexpress/releases)
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom-41BDF5.svg)](https://hacs.xyz)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
<!-- ha-marketplace:exclude-end -->

> 📦 Part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/), a family of package-tracking integrations for Home Assistant that all publish the same parcel format, statuses and events, so they plug into cross-carrier automations and the optional [Parcel Aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator). Browse the other carriers on the website.
>
> 💬 Questions or feedback? Join the discussion on the [Home Assistant community](https://community.home-assistant.io/t/packages-postnl-dhl-nl-dpd-and-gls-parcel-integration/112433/).

A custom Home Assistant integration that tracks your [YunExpress](https://www.yuntrack.com) parcels — a Chinese cross-border carrier behind many online-marketplace orders shipped from China to Europe, North America and elsewhere. YunExpress carries the parcel across the border and then hands it to a local carrier for the last leg; its tracking follows the parcel all the way to your door. No account is needed — you enter the tracking code yourself, just like on the Yuntrack website.

> [!IMPORTANT]
> **A `YT…` number is not always a YunExpress parcel.** YunExpress numbers look like `YT` followed by 16 digits, but other Chinese shipping networks hand out numbers of the same shape. This integration cannot tell them apart up front: it accepts the code and asks YunExpress. If YunExpress has no record of it, the parcel stays `unknown` and the log says so once. If that persists for more than a day or two, the number most likely belongs to another carrier — check your shop's shipping email for the carrier name. This is a lasting property of the number format, not something a later release will fix.

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Options](#options)
- [Removal](#removal)
- [Sensors](#sensors)
- [Parcel status reference](#parcel-status-reference)
- [No delivery forecast](#no-delivery-forecast)
- [Early release](#early-release)
- [Events](#events)
- [Services](#services)
- [Examples](#examples)
- [Debugging](#debugging)
- [Troubleshooting](#troubleshooting)
- [Related integrations](#related-integrations)
- [Disclaimer](#disclaimer)
- [Contributing](#contributing)
- [License](#license)

## Features

- Track any number of YunExpress parcels by tracking code — no account needed
- Per-parcel sensor with the canonical status (`registered` / `in_transit` / `out_for_delivery` / `delivered` / …), the carrier's own status text, the weight and a tracking deep-link
- The local carrier that delivers the last leg, with its own tracking link where YunExpress shares one (`raw.last_mile`)
- Hands a parcel over to the local carrier's own integration, when you have it set up (see [Hand-off to carrier integrations](#hand-off-to-carrier-integrations))
- Summary sensors: incoming parcels, recently delivered parcels
- `yunexpress.track_parcel` / `yunexpress.untrack_parcel` services, so a dashboard button can add a parcel
- A `contents` field on every parcel, set by you with `yunexpress.update_contents` (or the optional `contents` field of `track_parcel`); it titles the calendar event and shows on the next-delivery sensor
- Events + device triggers for no-code automations (parcel registered, status changed, delivered)
- Opt-in per-parcel status history
- Manual refresh button and a diagnostic last-update sensor

## Requirements

- Home Assistant 2025.12 or newer
- A YunExpress parcel and its tracking code — usually `YT` followed by 16
  digits, from the shop's shipping confirmation email — no account needed

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (recommended)

Click the button below to open this repository in the Marketplace, then install **YunExpress**:

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ha-parcel-integrations&repository=ha-yunexpress&category=integration)

Or add it by hand: in the Marketplace, choose the three-dot menu → **Custom repositories**, add `https://github.com/ha-parcel-integrations/ha-yunexpress` as an **Integration** and install **YunExpress**.

Restart Home Assistant if it asks you to.

### Manual

Copy `custom_components/yunexpress` into your `config/custom_components/` folder and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=yunexpress)

Add the integration via **Settings → Devices & Services → Add Integration → YunExpress**. There is nothing to fill in: the hub is created immediately (YunExpress tracking needs no account).

Then add parcels via the integration's **Configure** dialog, the [`yunexpress.track_parcel`](#services) service, or a [dashboard button](examples/dashboards/add_parcel_card.yaml). The tracking code is in the shop's shipping confirmation email.

## Options

Open **Configure** on the integration entry:

| Section | Option | Default | Description |
|---|---|---|---|
| Parcels | Add / remove | — | Manage the tracked tracking codes. Changes apply immediately, no restart. |
| Delivered parcels | Filter by / amount | last 7 days | How long delivered parcels stay visible on the delivered sensor. |
| Parcel history | Include status history | off | Adds a `history` attribute per parcel with each status update. |
| Carrier integrations | Hand off parcels to carrier integrations | on | Hands a parcel to its local carrier's integration once YunExpress has passed it on. |

Polling isn't one of these settings: the integration polls on a dynamic,
status-driven schedule with nothing to configure.

## Hand-off to carrier integrations

YunExpress carries a parcel out of China and then passes it to a local carrier
for the last leg. When that carrier has its own integration in the
[ha-parcel-integrations](https://ha-parcel-integrations.github.io/carriers/)
family and you have it set up, this integration hands the parcel over to it,
under the local carrier's own tracking number, and stops tracking it here, so
you do not see it twice. Today that covers **GOFO**, **DHL** (the `dhl`
integration; Germany and the Netherlands), **DPD** (a myDPD account; no
repair notice asks you to add it), **Poste Italiane**, **Ecoscooting**,
**eMile**, **bpost**, **Evri** and **USPS** (a USPS entry set up with API Tracking; no
repair notice asks you to add it).

- It is on by default and can be turned off under **Configure** → **Settings**.
  Turning it off tracks those parcels here again (they fire `registered` once
  more); they also stay in the carrier integrations.
- A handed-over parcel is not looked at here again. If you remove it from the
  carrier integration, or remove that integration, turn the hand-off off or
  untrack and re-add the code here to see it again.
- The parcel's `contents` goes along with it.
- A delivered parcel is never handed over, and a parcel stays here when the
  carrier integration refuses it (the log says so once).
- When a parcel goes to a carrier you have not set up, a repair notice links
  to that carrier's page. The parcel stays here until you add it.
- The local carrier is recognised by its website, which YunExpress links. A
  site we do not recognise yet logs one warning; tell us which carrier it was.

## Dynamic polling

Polling isn't a setting here — the integration adjusts its own cadence to
what your tracked parcels are actually doing:

- **Quiet hours** — no polling between 00:00–06:00 local time, aside from one
  catch-up check at each end of that window (around midnight and around 6
  AM), so an overnight update is never missed.
- **Hot (every 15 minutes)** — while any tracked parcel is out for delivery
  today. YunExpress gives no delivery window, so this starts as soon as a
  parcel goes out for delivery.
- **Normal (every 45 minutes)** — for anything else still on its way.
- **Fully paused** — once every tracked parcel has been delivered, or nothing
  is tracked at all, polling stops until you add a parcel back (adding one
  always triggers an immediate check, regardless of the pause).
- A small, fixed per-hub offset is added on top, so not every YunExpress
  hub out there polls at exactly the same second.

Each parcel is one request to YunExpress per poll.

## Removal

Standard HA removal applies: **Settings → Devices & Services → YunExpress → ⋮ → Delete**. Nothing is stored on YunExpress's side.

## Sensors

| Entity | Description |
|---|---|
| `sensor.yunexpress_incoming_parcels` | Number of active tracked parcels, full list under the `parcels` attribute |
| `sensor.yunexpress_parcel_<code>` | One per tracked parcel; state is the canonical status, attributes carry the full normalised parcel |
| `sensor.yunexpress_next_delivery` | Earliest expected delivery moment — always empty for now, see [No delivery forecast](#no-delivery-forecast) |
| `sensor.yunexpress_en_route_to_pickup_point` | Incoming parcels on their way to a pickup point that have not arrived yet (stays empty until a parcel shows that route) |
| `sensor.yunexpress_awaiting_pickup` | Incoming parcels that are ready to collect at a pickup point |
| `sensor.yunexpress_delivered_parcels` | Recently delivered parcels (see the retention option) |
| `calendar.yunexpress_deliveries` | Read-only calendar of expected deliveries — empty for now, see [No delivery forecast](#no-delivery-forecast) |
| `sensor.yunexpress_last_successful_update` | Diagnostic: when YunExpress was last polled successfully |

A delivered parcel moves from its per-parcel sensor to the delivered sensor automatically.

## Parcel status reference

The `status` field is the carrier-agnostic enum shared by the whole integration family:

| Status | Meaning |
|---|---|
| `registered` | YunExpress has received the shipment details; the parcel is not with them yet |
| `in_transit` | Moving through YunExpress's network, including customs, the flight and the hand-over to the local carrier |
| `out_for_delivery` | With the local courier today |
| `at_pickup_point` | Waiting for you at a pickup point or parcel locker |
| `delivered` | Delivered |
| `problem` | A delivery attempt failed, or the sender's goods were held up |
| `unknown` | YunExpress has no record of the code yet (see the note at the top), or a status we have not mapped yet |

YunExpress reports each step as an English sentence rather than a code. A hand-over to the local carrier ("Delivered to local carrier") is not a delivery and reads as `in_transit`. Sentences relayed from the local carrier differ per country, so an unrecognised one falls back to the newest step that is recognised and logs a one-shot warning asking you to report it. A handful of steps that YunExpress and its partners use for two different things — a proof-of-delivery notice, a vehicle being loaded, an exception being lifted — are left unmapped on purpose and stay silent: the parcel keeps the state of its newest clear step instead of being guessed at. A failed delivery attempt and a sender-side hold do appear, and read as `problem`. A return has never been seen, so `returning` never appears until a real parcel shows what that looks like.

The carrier's own human-readable text is always available as `raw_status`.

## No delivery forecast

None of the YunExpress parcels seen so far carried an expected delivery date. The response has fields for one, and the integration logs a one-shot warning the first time they are filled in, but until a real parcel shows what they mean:

- `sensor.yunexpress_next_delivery` never has a state.
- The **Deliveries** calendar never has an event.
- `yunexpress_parcel_delivery_time_changed` never fires.

YunExpress sends times without a time zone, and one parcel's timeline runs through China and the destination country. Times in the status history and the delivery time are read in your Home Assistant time zone, so a step may be off by the difference to the clock it was recorded on.

## Early release

This integration has been built and checked against a real delivered parcel, but several parts of YunExpress's tracking have not been seen yet — a failed delivery, a return, a held-up customs clearance, the wording of every country's local carrier, and the delivery estimate above. Each of those logs a one-shot warning with a link to report it when it first shows up. Please do — that is how the mapping grows.

## Events

The integration fires these on the event bus (also available as device triggers on the YunExpress device):

| Event | When |
|---|---|
| `yunexpress_parcel_registered` | A new parcel appears in the active list |
| `yunexpress_parcel_status_changed` | A parcel's canonical status changes (`old_status` / `new_status` in the payload), except the final hop to delivered |
| `yunexpress_parcel_delivered` | A parcel is delivered |
| `yunexpress_parcel_delivery_time_changed` | The expected delivery window changes — never fires for now, see [No delivery forecast](#no-delivery-forecast) |

Every payload is the full normalised parcel plus the hub's `device_id`. Events are suppressed on the first refresh after start-up.

## Services

| Service | Fields | Description |
|---|---|---|
| `yunexpress.track_parcel` | `tracking_code`, `contents` (optional) | Start tracking a parcel, optionally noting what is in it |
| `yunexpress.untrack_parcel` | `tracking_code` | Stop tracking a parcel |
| `yunexpress.update_contents` | `tracking_code`, `contents` (optional) | Set what is in a parcel, in your own words; empty clears it |

## Examples

Ready-to-paste automations and dashboard snippets live in [`examples/`](examples/), including tracking a new parcel straight from a dashboard.

### Community Lovelace cards

Third-party cards that work with this integration's sensors:

- [jonisnet/ha-parcel-card](https://github.com/jonisnet/ha-parcel-card)
- [klaptafel/ha-package-tracker-card](https://github.com/klaptafel/ha-package-tracker-card)

## Debugging

```yaml
logger:
  logs:
    custom_components.yunexpress: debug
```

## Troubleshooting

- **A parcel shows `unknown` and the log says YunExpress has no record of it** — a brand-new parcel can take a day to appear. If it never does, the code most likely belongs to another carrier that uses the same `YT…` number format; check the shop's shipping email for the carrier name.
- **"YunExpress rejected the tracking request"** — YunExpress changed how its tracking website talks to its servers. Nothing on your side can fix this; please [open an issue](https://github.com/ha-parcel-integrations/ha-yunexpress/issues/new) and the integration will be updated.
- **A status logs "Unrecognised YunExpress status"** — please [open an issue](https://github.com/ha-parcel-integrations/ha-yunexpress/issues/new?template=unrecognised_status.yml) with the logged line so the mapping can be extended.

## Related integrations

This integration is part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/) — a family of
parcel-carrier integrations that all publish the same canonical parcel format,
statuses and events.

- [**Parcel Aggregator**](https://github.com/ha-parcel-integrations/ha-parcel-aggregator) rolls every installed carrier
  up into one set of sensors.
- Browse [the organisation](https://ha-parcel-integrations.github.io/) for the current list of supported carriers.

## Disclaimer

This is an independent, community-built project. It is not affiliated with, endorsed by, sponsored by, or supported by YunExpress, Home Assistant, or any other third party referenced in this project. Please don't contact YunExpress for support with this integration.

All third-party trademarks, trade names, product names, logos, and other brand assets are the property of their respective owners. References to them are solely to identify the relevant carrier or service and do not imply affiliation, sponsorship, or endorsement. Nothing in this project grants or implies any licence or right to use third-party brand assets.

This integration may rely on public, unofficial, or undocumented carrier interfaces, accessed with your own account or API key where required. These may change or be withdrawn without notice and may be subject to YunExpress's terms. Data is sent only to YunExpress's own services or those of its group; this project operates no servers of its own. You are responsible for ensuring that your use complies with applicable law and those terms. Use is at your own risk; see the [licence](LICENSE) for warranty limitations.

This integration uses the same public tracking endpoint as the YunExpress consumer website.

## Contributing

Pull requests and issues are welcome. Please open an issue before
submitting a large change.

## License

[MIT](LICENSE)
