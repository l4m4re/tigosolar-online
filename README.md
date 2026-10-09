> [!CAUTION]
> # ⛔ This integration is discontinued — use [tigosolar-local](https://github.com/Bobsilvio/tigosolar-local)
>
> **EN** — tigosolar-online has been **merged into [tigosolar-local](https://github.com/Bobsilvio/tigosolar-local)**
> (v4.0.0+), where this cloud engine is now the **Cloud source**, next to the local CCA / ESP32 sources.
> This repository is **archived** and will receive no more updates or fixes.
>
> **Your entities and history are kept.** Both integrations use the same `tigo` folder:
> **do not delete** the Tigo integration in *Settings → Devices & Services*, just swap the files:
>
> 1. **HACS → Tigo Energy (tigosolar-online) → ⋮ → Remove**
> 2. **HACS → ⋮ → Custom repositories** → add `https://github.com/Bobsilvio/tigosolar-local` (Integration) and download **Tigo Energy**
> 3. **Restart Home Assistant** — the existing entry is migrated automatically.
>
> [![Open tigosolar-local in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=bobsilvio&repository=tigosolar-local&category=integration)
>
> ---
>
> **IT** — tigosolar-online è stata **unita in [tigosolar-local](https://github.com/Bobsilvio/tigosolar-local)**
> (v4.0.0+), dove questo motore cloud è ora la **sorgente Cloud**, accanto alle sorgenti locali CCA / ESP32.
> Questo repository è **archiviato** e non riceverà più aggiornamenti né correzioni.
>
> **Entità e storico vengono mantenuti.** Le due integrazioni usano la stessa cartella `tigo`:
> **non eliminare** l'integrazione Tigo da *Impostazioni → Dispositivi e servizi*, sostituisci solo i file:
>
> 1. **HACS → Tigo Energy (tigosolar-online) → ⋮ → Rimuovi**
> 2. **HACS → ⋮ → Repository personalizzati** → aggiungi `https://github.com/Bobsilvio/tigosolar-local` (Integrazione) e scarica **Tigo Energy**
> 3. **Riavvia Home Assistant** — la configurazione esistente viene migrata in automatico.

[![Sample](https://storage.ko-fi.com/cdn/generated/zfskfgqnf/2025-03-07_rest-7d81acd901abf101cbdf54443c38f6f0-dlmmonph.jpg)](https://ko-fi.com/silviosmart)

## Supportami / Support Me

Se ti piace il mio lavoro e vuoi che continui nello sviluppo delle card, puoi offrirmi un caffè.\
If you like my work and want me to continue developing the cards, you can buy me a coffee.


[![PayPal](https://img.shields.io/badge/Donate-PayPal-%2300457C?style=for-the-badge&logo=paypal&logoColor=white)](https://www.paypal.com/donate/?hosted_button_id=Z6KY9V6BBZ4BN)

Non dimenticare di seguirmi sui social:\
Don't forget to follow me on social media:

[![TikTok](https://img.shields.io/badge/Follow_TikTok-%23000000?style=for-the-badge&logo=tiktok&logoColor=white)](https://www.tiktok.com/@silviosmartalexa)

[![Instagram](https://img.shields.io/badge/Follow_Instagram-%23E1306C?style=for-the-badge&logo=instagram&logoColor=white)](https://www.instagram.com/silviosmartalexa)

[![YouTube](https://img.shields.io/badge/Subscribe_YouTube-%23FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://www.youtube.com/@silviosmartalexa)

# Tigo Energy Integration for Home Assistant

This is a custom integration for [Home Assistant](https://www.home-assistant.io/) that allows you to monitor your **Tigo Energy solar system**, including each individual panel, through Tigo's cloud APIs.

---

## 🆕 v2 — Tigo **v4** cloud API (this fork)

This is a fork of [Bobsilvio/tigosolar-online](https://github.com/Bobsilvio/tigosolar-online)
upgraded to Tigo's current **v4** cloud API (`mapi.tigoenergy.com`, the API the
official Tigo mobile app uses), with the legacy **v3** API kept as an automatic
fallback. Highlights:

- **API selection**: `auto` (try v4, fall back to v3), `v4`, or `v3` — set at
  setup and changeable in **Options**.
- **Token lifecycle**: long-lived token persisted across restarts; transparent
  re-login on expiry/401, with a proper **re-authentication** flow.
- **Two connection modes**: use an authenticated Tigo account, or connect
  read-only with a Tigo public-share URL. Public-share mode does not need a
  Tigo account or Premium subscription.
- **Premium toggle**: authenticated accounts can declare whether they have a
  Tigo EI Premium subscription; non-premium accounts degrade gracefully to
  system-level data instead of erroring.
- **Resilience for Tigo's flaky cloud**: exponential backoff with jitter,
  **strict respect of throttling** (`429` / `503` + `Retry-After`), a
  `binary_sensor` showing Tigo API connectivity, and a Repair issue raised
  during prolonged outages (auto-cleared on recovery).
- **Efficient polling**: incremental per-minute fetch (no duplicate history),
  night skip, and CCA-cadence skip so we never hammer the API.
- **Energy Dashboard**: a monotonic lifetime **Production** sensor
  (`kWh`, `total_increasing`) that survives restarts and midnight resets — add
  it under *Settings → Energy → Solar production*.
- **Diagnostics**: redacted downloadable diagnostics + optional verbose logging
  and an extra-hardware probe (see below).

### Energy Dashboard setup

Add **`sensor.tigo_system_production`** as a *Solar production* source under
**Settings → Energy**. Use that sensor (not "Production Today"): it is a
monotonic `total_increasing` kWh counter, so Home Assistant's long-term
statistics handle midnight/DST correctly. "Production Today" and per-panel
"Energy" sensors are also available for tiles/automations.

### A note on DUO modules

Tigo `TS4-R-X-DUO` optimizers have a **single** input with two panels wired in
series, so they report **one** voltage/current/power value and appear as a
single "panel" — this is expected, not a missing panel.

### Got inverters / meters / batteries? Help extend the integration

This fork was developed on a panels-only system. If your account has
**monitored inverters, net/consumption meters, or batteries**, enable
*Options → "Probe & log extra hardware"* (and optionally *Verbose debug
logging*), reproduce the data in the Tigo app, then download
**Settings → Devices & Services → Tigo → ⋯ → Download diagnostics**
(secrets are redacted) and open an issue with it attached. That payload is
what we need to add v4 support for that hardware.

⚠️ Data is Not Real-Time

    🔄 Note: The data is not real-time. The web system requests and updates data at fixed intervals (every X minutes).
    This limitation applies to the TAP → CCA communication.

The TAP sends data to the CCA sporadically and not all at once. Sometimes it only sends data from one panel at a time, and the logic behind this timing is not clear.

Here’s an example captured using TAPTAP (this system has 20 panels). After more than 10 minutes, only some of the panels had sent data:

{"gateway":{"id":4609},"node":{"id":17},"timestamp":"2025-04-15T15:43:09.291106+02:00",...}
{"gateway":{"id":4609},"node":{"id":17},"timestamp":"2025-04-15T15:43:11.291106+02:00",...}
{"gateway":{"id":4609},"node":{"id":13},"timestamp":"2025-04-15T15:43:45.299594+02:00",...}
{"gateway":{"id":4609},"node":{"id":13},"timestamp":"2025-04-15T15:43:47.299594+02:00",...}
{"gateway":{"id":4609},"node":{"id":9},"timestamp":"2025-04-15T15:45:09.286432+02:00",...}
...

As you can see, each node (panel) sends data independently, and delays between updates can be significant.

## Images
<img src="image/1.png" alt="EP Cube Logo" width="450"/> <img src="image/2.png" alt="EP Cube Icon" width="450"/>
<img src="image/3.png" alt="EP Cube Icon" width="450"/> <img src="image/4.png" alt="EP Cube Icon" width="450"/>
<img src="image/5.png" alt="EP Cube Icon" width="450"/>
## 🔧 Features

- Supports both **system-level** and **panel-level** data
- Automatically discovers all **panels**, grouped by Inverter / MPPT / String
- Creates one device per panel, with multiple sensors:
  - Power (W)
  - Voltage In (V)
  - Current In (A)
  - Signal Strength (RSSI)
- Includes system summary sensors:
  - Daily Energy (kWh)
  - YTD Energy (kWh)
  - Lifetime Energy (kWh)
  - Current DC Power (W)
- Fully compatible with **Home Assistant Energy Dashboard**
- Uses Tigo API v4 (`mapi.tigoenergy.com`) with v3 fallback for account mode,
  and the public-share chart API in public mode
- No polling overload: optimized with a **shared data coordinator**

## 📦 Installation

### 1. Manual Installation

1. Download this repository
2. Copy the contents into your Home Assistant `custom_components/tigo/` folder
3. Restart Home Assistant

### 2. HACS (optional, if published)

To be added when available via HACS.

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=bobsilvio&repository=tigosolar-online&category=integration)

## ⚙️ Configuration

1. Go to **Settings > Devices & Services**
2. Click **Add Integration**
3. Search for **Tigo Energy**
4. Choose **Tigo account** and enter your account email/password, or choose
   **Tigo public share** and paste the complete `https://ei.tigoenergy.com/p/...`
   URL.
5. Done! The integration validates the connection and discovers the system,
   strings, and panels automatically.

Public-share URLs are bearer credentials. Anyone who has the URL can read the
same information exposed by Tigo's public page, so store it like a secret and
do not include it in screenshots or diagnostics.

## 🧪 Entities Created

### Panel Devices (One per panel)

- `sensor.panel_<name>_power`
- `sensor.panel_<name>_voltage_in`
- `sensor.panel_<name>_current_in`
- `sensor.panel_<name>_rssi`
- `sensor.panel_<name>_reclaimed_power` (available when enabled)

### System Summary Sensors

- `sensor.tigo_<system_id>_production_today` *(kWh)*
- `sensor.tigo_<system_id>_production` *(kWh)*
- `sensor.tigo_<system_id>_current_power` *(W)*

All energy sensors are classified with the appropriate `device_class` and `state_class` for dashboard compatibility.

Public-share mode currently exposes per-panel minute **Power** and daily
**Energy**, plus the system power and energy sensors. The public chart also
contains a reclaimed-power series, exposed as a reclaimed-power sensor by
default for public shares. Voltage, current, and RSSI require the
authenticated API when Tigo publishes them for an account.

### Public-share API surface

The public client loads the share page to obtain the system ID and the short
lived `wssJwt` cookie, then sends same-origin requests with that bearer token:

```text
GET https://ei.tigoenergy.com/data/systemconfig?sysid=<system_id>
GET https://ei.tigoenergy.com/api/v4/data/aggregate
    ?systemId=<system_id>&view=gen&output=echart&type=bar&agg=min
    &start=YYYY-MM-DD%20HH:MM:SS&end=YYYY-MM-DD%20HH:MM:SS
    &reclaimed=true&outOfSync=false&ids=<comma-separated-node-ids>
GET https://ei.tigoenergy.com/api/v4/system/summary/aggenergy
    ?system_id=<system_id>&date=YYYY-MM-DD&temp=energy
    &resourceId=data-YYYY-MM-DD-energy
GET https://ei.tigoenergy.com/system/summary/systeminfo
    ?system_id=<system_id>&date=YYYY-MM-DD
    &resourceId=dateinfo-<system_id>&v=0.1.0
```

`systemconfig` supplies the complete inverter/string/panel tree. The
multi-panel aggregate request returns one `solar_base-<node_id>` series per
optimizer and one `solar_reclaimed-<node_id>` series when reclaimed power is
requested. The finest observed public resolution is one minute; the endpoint
also accepts coarser `hour`, `day`, `month`, and `year` aggregations. The
system-info request supplies sunrise, sunset, timezone, and public feature
flags so the coordinator can avoid night polling. The public share exposes the
history retained by Tigo's web chart. The coordinator requests a 30-minute
trailing current-day window because a live refresh showed the CCA data lagging
the clock by about 17 minutes; this keeps delayed minute values visible without
increasing the request count. Use the repository's `tools/tigo` history dumper
for a complete backfill; it runs separately from the Home Assistant polling
loop.

## 🔐 Security Notice

Account credentials are stored in Home Assistant's config entry system. In
public-share mode only the share URL and discovered system ID are stored. All
communication with Tigo servers is HTTPS encrypted; a public share URL itself
grants read access to the shared installation.

## 🧱 Dependencies

- `aiohttp` (installed automatically by Home Assistant)

## 🛠 Development Notes

- A **single shared `DataUpdateCoordinator`** drives all entities (no per-panel polling).
- Telemetry is fetched **incrementally** (only minutes newer than the last processed one) so history is not spammed; energy is polled less often (default 5 min).
- Public-share panel telemetry uses one aggregate request containing all panel
  IDs. Each scan requests a recent 30-minute minute window for the current day;
  historical bulk downloads belong in the repository's `tools/tigo` downloader
  and are not run by Home Assistant.
- Polling backs off on errors and **respects `Retry-After`/429/503**; it skips at night and when the CCA's `lastData` has not advanced.
- Topology (layout + equipment order) is retrieved at setup; equipment-order drift is detected and the mapping rebuilt.

## 🙏 Credits

Originally built and maintained by [Bobsilvio](https://github.com/Bobsilvio/tigosolar-online) (Apache-2.0).

v2 (Tigo v4 API upgrade, resilience, Energy Dashboard, diagnostics) by
[TerryFrench](https://github.com/TerryFrench/tigosolar-online), with the
intent to contribute back upstream.

Inspired by the great work of [MartinStoffel's Tigo Integration](https://github.com/MartinStoffel/tigo)

See `NOTICE` for full attribution.

---

**Not affiliated with Tigo Energy. Use at your own risk.**
