# Tigo public-share API investigation

This folder is a standalone, read-only prototype. It does not modify or depend
on the Growatt integration or Home Assistant runtime. The public share used for
the investigation is the user's own system; its token is intentionally omitted
from this repository.

## Home Assistant historical tooling

Home Assistant-specific historical reconstruction, native-hour auditing,
quality gates, and Recorder import tooling now live in
`external/home-energy-manager/tools/tigo/`, with tests in
`external/home-energy-manager/tests/tigo/`. The HEM migration mission owns
staging-only imports and provenance; this repository retains reusable Tigo API
and source-analysis tooling. Production access remains read-only.

`audit_minute_coverage.py` separately counts raw `null`, explicit-zero,
positive, negative, and invalid samples by archive-local clock hour. It does
not estimate energy or reinterpret `null` as zero. The deterministic JSON
report omits power values and optimizer IDs, but should still be stored
privately because its time profile reveals household production patterns. From
the workspace root:

```sh
PYTHONPATH=external/tigosolar-online uv run --no-sync \
  python external/tigosolar-online/tools/tigo/audit_minute_coverage.py \
  --input external/tigosolar-online/tools/tigo/data/min \
  --output .staging/energy-history/tigo-minute-coverage-20261128.json
```

`audit_solar_day_coverage.py` classifies the same sample states against
Astral sunrise/sunset and civil dawn/dusk, using the location read at runtime
from the staging HA `.storage/core.config`. The coordinates stay in memory.
Schema v2 omits optimizer IDs and per-sample power values, but includes
aggregate-only magnitude bands/quantiles for positive night samples; keep the
report private. It retains night positives, twilight samples, and panel-day
files without numeric daylight samples as reviewable evidence. It does not
infer that a null during daylight is a communication outage. The analysis
dependency is pinned in `requirements-analysis.txt`. Store the report privately:

```sh
PYTHONPATH=external/tigosolar-online uv run --no-sync \
  python external/tigosolar-online/tools/tigo/audit_solar_day_coverage.py \
  --input external/tigosolar-online/tools/tigo/data/min \
  --ha-core-config .staging/ha-config/.storage/core.config \
  --output .staging/energy-history/tigo-solar-day-coverage-v2-20261128.json
```

Schema v1 reports remain unchanged. The v2 aggregate separately counts
positive samples by local hour/month, optimizer-day file, and distance from the
civil-night boundary; it does not retain individual values or create a
night-zero estimate.

`audit_coincident_solar_gaps.py` aligns all optimizer samples by UTC instant
and summarizes coincident nulls inside the same modeled sun-up window. It
separates explicit null values from missing optimizer timestamps, reports the
longest continuous all-optimizer null run, and emits no optimizer IDs,
coordinates, or sample power values. The API's day-level `dataAvailable` flag
is retained as an aggregate and must not be interpreted as minute-level link
status. A coincident null run can be consistent with a communication outage,
but does not prove Wi-Fi loss or missing physical production. Keep the private
aggregate report under `.staging/energy-history/`:

```sh
PYTHONPATH=external/tigosolar-online uv run --no-sync \
  python external/tigosolar-online/tools/tigo/audit_coincident_solar_gaps.py \
  --input external/tigosolar-online/tools/tigo/data/min \
  --ha-core-config .staging/ha-config/.storage/core.config \
  --output .staging/energy-history/tigo-coincident-solar-gaps-YYYYMMDD.json
```

`analyze_string_profiles.py` compares the daily timing of String A and String
B using the sanitized `samples/system-layout.json` membership. It requires at
least 600 non-null samples per optimizer and at least 600 shared local minutes
in its fixed 06:00–20:00 window with every optimizer present. It reports two
separate indicators—power-weighted local-time centroid and fraction of energy
before noon—without inferring compass orientation. The run is offline,
day-bounded in memory, rejects ambiguous DST labels, and does not interpolate.
Use its result only as a hypothesis about relative morning exposure; physical
orientation needs independent installation evidence.

```sh
python3 -m tools.tigo.analyze_string_profiles \
  --input tools/tigo/data/min \
  --layout tools/tigo/samples/system-layout.json \
  --start 2025-01-01 --end 2025-12-31 \
  --report /tmp/tigo-string-profile-report.json
```

Historical reconstruction and Recorder import commands are documented with
their implementation in the HEM repository referenced above.

The live page, network requests, and saved `Tigo.zip` assets were inspected on
18–19 September 2026. The public-share investigation and the authenticated
comparison below used only the user's own system. Credentials and bearer tokens
were kept in memory for the probes and were not stored in this repository.

## Findings

### Historical data and monthly production

The share exposes system and optimizer PV-generation history back to July 2023.
The calendar starts on 12 July 2023 with no value; the first production day is
13 July. All 20 optimizer IDs returned all three non-null monthly series in
August 2026 and in July 2023. A one-day `agg=min` request for 13 July 2023
returned 1,440 minute slots for each series on every optimizer. This is the
oldest production day verified, not a proven server retention boundary. Minute
requests spanning 2, 7, and 31 days returned HTTP 400; a one-day request
succeeded. One day is therefore the largest confirmed minute-data chunk.

Monthly production since October 2025 is below. Values are converted from API
Wh to kWh. September 2026 is partial through 18 September.

| Month | System production |
| --- | ---: |
| 2025-10 | 222.07 kWh |
| 2025-11 | 99.23 kWh |
| 2025-12 | 88.65 kWh |
| 2026-01 | 100.49 kWh |
| 2026-02 | 169.68 kWh |
| 2026-03 | 494.52 kWh |
| 2026-04 | 721.79 kWh |
| 2026-05 | 823.95 kWh |
| 2026-06 | 844.46 kWh |
| 2026-07 | 830.82 kWh |
| 2026-08 | 722.42 kWh |
| 2026-09 (partial) | 290.10 kWh |

The system-level monthly response is preserved in
[`samples/system-monthly.json`](samples/system-monthly.json). It contains the
same `Total`, `Solar Base`, and `Solar Reclaimed` series returned by the live
API.

### Reclaimed power

The minute-history files downloaded by `dump_history` already contain reclaimed
power. Each optimizer response has `solar-total`, `solar_base-<node_id>`, and
`solar_reclaimed-<node_id>` series. For example, A1 on 1 August 2023 has 880
non-null reclaimed-minute values; at 06:07 the response contains 2.64 W base,
0.36 W reclaimed, and 3 W total. The same series is present for every panel
sampled in the running download.

The public API can lag the current clock. During a live check at 13:32 local
time, `systeminfo` and `aggenergy` reported `lastData=13:15`; a 13:00–13:32
aggregate request returned both base and reclaimed values through 13:15, then
nulls. The HA client therefore uses a 30-minute current-day window. Its
`aggenergy` response also exposes per-panel daily values and
`dailyStats.total_agg_reclaimed`.

### Authenticated account comparison

The account login was tested on 19 September 2026 through the same read-only
API used by the Tigo application:

```text
POST https://mapi.tigoenergy.com/api/v3/user/login?type=8
{"username":"<email>","password":"<password>"}
```

The login succeeded for system `87406` and returned an `Installer` account, but
`has_premium` was false and the feature list was still only
`Display.energy`, `Display.pin`, and `Display.reclaimedPower`. The authenticated
chart endpoint returned the same values as the public share in direct
comparisons:

* `agg=month` returned 81 calendar points from January 2020 through September
  2026, with only 39 non-null points from July 2023 onward, for both the system
  and A1.
* `agg=year` returned four non-null years (2023–2026).
* `agg=min` returned 1,440 slots for both the system and A1 on 1 August 2023;
  the populated values and timestamps matched the public response.
* The current-day authenticated summary returned 20 ordered panel columns for
  both `pin` and `reclaimedPower`. `vin`, `iin`, and `rssi` returned empty
  datasets, just as in the public capability set.

The login does expose useful diagnostics that are not present in the public
share:

* `/api/v4/equipment-status/summary` returned panel and unit summaries with
  zero warning, error, and unknown counts.
* `/api/v4/equipment-status/latest` returned 21 records (20 panels plus the
  unit).
* `/api/v3/inverters/list` returned one monitored inverter and
  `/api/v3/sources/list` returned one CCA/source record.
* The generator list was empty; battery and heat-pump endpoints reported that
  those device classes are not available for this installation.

The authenticated GUI's System View also confirms the layout data used for a
future animation: `hasMonitoredModules=true`, `first_day=2023-07-12`,
`last_day_with_data` is the current CCA timestamp, and the page exposes
background, sun, timeline, objects, and objects-data layers plus a Panels
Performance Mode toggle. The panel coordinates and labels still come from the
system configuration; no explicit `shade` or per-panel colour state appeared in
the responses.

Chromium network capture of the account pages showed these read-only calls:

```text
GET /api/v4/system/summary/aggenergy?system_id=87406&date=YYYY-MM-DD&temp=energy&resourceId=...
GET /api/v4/system/summary/summary?system_id=87406&date=YYYY-MM-DD&temp=pin&uid=<CCA>&resourceId=...
GET /api/v4/system/summary/aggpower?system_id=87406&prefill=false&date=YYYY-MM-DD&resourceId=...
GET /api/v4/system/summary/lastvalue?system_id=87406&resourceId=...
GET /api/v4/data/aggregate?systemId=87406&view=gen&output=echart&type=bar&agg=hour&start=YYYY-MM-DD&end=YYYY-MM-DD&reclaimed=true&outOfSync=false
GET /api/v4/system/summary/calendar?systemId=87406&output=map
GET /api/v4/equipment-status/latest?systemId=87406
GET /api/v4/equipment-status/summary?systemId=87406
GET /api/v4/equipments?systemId=87406
```

The browser sends the short-lived `wssJwt` cookie as a Bearer token on the
`/api/v4` calls. A direct request made with only the login session cookie
returned 401, so an authenticated client must reproduce that token/header
step. The System View also declares `wss://wss.tigoenergy.com:443`, although no
additional live stream was needed for these read-only checks.

Authenticated access therefore does not extend the available PV history or
add voltage, current, or RSSI for this system. It is useful for a future
diagnostics/status extension, while the public-share client remains sufficient
for the panel production history and requires no stored password.

### Resolutions, units, and scope

The Basic Charts page sends these `agg` values:

| `agg` | Meaning | Returned unit |
| --- | --- | --- |
| `min` | One-minute slots | W |
| `hour` | Hourly energy | Wh |
| `day` | Daily energy | Wh |
| `month` | Monthly energy | Wh |
| `year` | Yearly energy | Wh |

Minute samples are average power for the minute. For example, summing the
system's minute values for a day and dividing by 60 reproduces that day's Wh
total within rounding. An earlier direct A1 check returned 39 non-null monthly
points from July 2023 through September 2026; July 2023 is partial. The other
19 optimizers returned the same first month and the same three series in those
direct checks. The later system-month refresh is described below.
The request's `start` and `end` are inclusive calendar dates; response labels
use the system's `Europe/Amsterdam` timezone. Minute labels have the form
`YYYY-MM-DD HH:MM:SS`, while month labels use the first day of each month.

The system-only `agg=hour` request was verified with inclusive calendar-month
ranges and is now downloaded in month chunks (minute requests remain daily).
The 41 local system chunks cover 2023-07-13 through 2026-11-28; query metadata
preserves the partial July 2023 and November 2026 bounds. The series contains
every elapsed local hour in order: 743 labels in a spring-transition month and
745 in an autumn-transition month, where the repeated `02:00` label must not
be deduplicated. Summing numeric `solar_total` points matches the system's
monthly aggregate within 1 Wh for all 39 fully covered months. This verifies
cross-aggregation consistency, not completeness of physical production; null
hours remain missing data, not measured zero.

The native-hour aggregate audit, historical reconstruction, quality gate, and
Recorder import candidate generation moved with the Home Assistant-specific
tooling described above. Run those commands from the HEM repository so the
mission manifest and tests travel with the implementation; keep generated
household reports under the private staging directory.

With `view=gen`, omitting `ids` returns system generation. Adding
`ids=<numeric-node-id>` selects a string or optimizer. The system returns
`Total`, `Solar Base`, and `Solar Reclaimed`; an optimizer returns `Total`,
`<panel> Base`, and `<panel> Reclaimed`. Every optimizer returned non-null
monthly values in the two tested months (July 2023 and August 2026) and
non-null minute values on 13 July 2023. Per-panel daily Wh is also returned by
the System View's `aggenergy` endpoint.

Other Basic Charts views were checked in the public UI. Inverter AC generation,
distribution, grid, consumption, and battery views returned no non-null values.
The System View metadata reports no battery, consumption meter, or net meter,
which is consistent with those empty series. The only populated measurement
family observed is PV generation and its base/reclaimed breakdown.

| Basic Charts selection | `view` | Observed data |
| --- | --- | --- |
| PV generation | `gen` | System and optimizer production series |
| Inverter AC generation | `ac-gen` | No non-null values |
| Distribution | `dist` | No non-null values |
| Grid | `grid` | No non-null values |
| Consumption | `consumption` | No non-null values |
| Battery | `battery` | No non-null values |

The public Overview uses `view=solar` for its system summary chart. The system
calendar uses a separate endpoint and is not the same as the optimizer series.

### Optimizer IDs

IDs are from `GET /data/systemconfig?sysid=87406` and were cross-checked against
the per-node aggregate response. Layout coordinates are in
[`samples/system-layout.json`](samples/system-layout.json); serial numbers,
network identifiers, and site/contact fields were removed from that sample.
The chart `systemId` is `87406`; the inventory root node is `85656876`, inverter
1 is `85656989`, String A is `85656992`, and String B is `85657001`. Selecting a
string in Basic Charts also uses the string's numeric ID in `ids`.

| String | Panel | Node ID | String | Panel | Node ID |
| --- | --- | ---: | --- | --- | ---: |
| A | A1 | 85656993 | B | B1 | 85657002 |
| A | A2 | 85656994 | B | B2 | 85657003 |
| A | A3 | 85656995 | B | B3 | 85657004 |
| A | A4 | 85656996 | B | B4 | 85657005 |
| A | A5 | 85656997 | B | B5 | 85657006 |
| A | A6 | 85656998 | B | B6 | 85657007 |
| A | A7 | 85656999 | B | B7 | 85657008 |
| A | A8 | 85657000 | B | B8 | 85657009 |
|  |  |  | B | B9 | 85657010 |
|  |  |  | B | B10 | 85657011 |
|  |  |  | B | B11 | 85657012 |
|  |  |  | B | B12 | 85657013 |

The dumper requests each optimizer directly. String A and String B totals can
be derived by aligning and summing A1–A8 and B1–B12 by timestamp, without extra
API calls.

### Public System View and panel layout

The public System View route is `/p/<share-token>/fleet/system/view/index?sysid=87406`.
The page displays a roof/canvas layout with positioned panels, daily Wh values,
a sun layer, background, object and object-data layers, timeline controls, and
a `Panels Performance Mode` option. The panel layout returned by
`/system/summary/config?system_id=87406&resourceId=config&v=0.1.0` contains
position fields `M` and `L`; these correspond to the canvas x/y positions in
the screenshot and the sanitized sample.

The daily panel values come from
`/api/v4/system/summary/aggenergy?system_id=87406&date=YYYY-MM-DD&temp=energy`.
That response has a `dataset` keyed by optimizer ID and a system total in
`dailyStats.total_agg_energy`; it also reports `total_agg_reclaimed`. A small
sanitized example for 18 September 2026 is in
[`samples/daily-panel-energy.json`](samples/daily-panel-energy.json).
`/system/summary/systeminfo?system_id=87406&date=YYYY-MM-DD` provides date
information including sunrise and sunset for the sun layer.

The browser requests have this shape; `resourceId` suffixes and `_` cache
busters vary by page load:

```text
GET /system/summary/config?system_id=87406&resourceId=config&v=0.1.0&_=<cache-buster>
GET /system/summary/systeminfo?system_id=87406&date=2026-09-18&resourceId=dateinfo-<id>&v=0.1.0&_=<cache-buster>
GET /api/v4/system/summary/aggenergy?system_id=87406&date=2026-09-18&temp=energy&resourceId=data-<id>&v=0.1.0&_=<cache-buster>
```

On the inspected day all panels appeared green with a yellow vertical strip.
Toggling `Panels Performance Mode` did not produce a visible change in this
public view. The public Guest view has day navigation, but its playback and
rewind controls are disabled; the visible slider controls zoom rather than
time-of-day. The Basic Charts page does expose historical minute values.

No response inspected contains an explicit `shade`, `shadow`, or panel-color
state, and the color thresholds could not be verified. A future HA layout could
use the measured panel coordinates and minute power to animate the day. Coloring
a panel by its output relative to a clear-sky baseline or comparable panels
could suggest shading, but that would be a derived estimate. Panel orientation,
cloud effects, string differences, and Tigo's proprietary performance-mode
thresholds would need to be accounted for before calling it a shade detector.

## Requests and authorization

The public overview page provides a `GLOBALTIGONOCONFLICT` object with
`systemId`, `nodeAggregateUrl`, and `calendar`. The older Charts page in
`Tigo.zip` uses `SYSTEM_ID`, `DATA_AGGREGATE_URL`, and `CALENDAR_URL`; both
variants were observed live or in the saved frontend assets.

The browser makes this request for a system monthly chart:

```http
GET https://ei.tigoenergy.com/api/v4/data/aggregate?systemId=87406&view=gen&output=echart&type=bar&agg=month&start=2025-10-01&end=2026-09-30&reclaimed=true&outOfSync=false
Accept: application/json, text/plain, */*
Authorization: Bearer <wssJwt cookie value>
Referer: https://ei.tigoenergy.com/p/<share-token>/fleet/system/charts/index
Cookie: <cookies set by the public share page>
```

For a node chart, append `&ids=85656993` for A1. For the calendar the UI calls
`GET /api/v4/system/summary/calendar?systemId=87406&output=map`. It also loads
`GET /data/systemconfig?sysid=87406` to build the node selector.

The share page sets a `wssJwt` cookie. The frontend uses that value as the
`Authorization: Bearer ...` token and sends its session cookies as well. The
Python client follows the same pattern using an in-memory cookie jar. An
unauthorized request and a request using the separate `jwt` cookie returned
HTTP 401. This prototype does not log in, persist cookies, or print the token.
It is restricted to HTTPS on `ei.tigoenergy.com` and a `/p/<token>` share URL.

### Reproduce with curl

The commands below keep the cookie jar and response in a temporary directory.
Do not enable shell tracing (`set -x`), because the bearer token is held in a
shell variable.

```bash
export TIGO_SHARE_URL='https://ei.tigoenergy.com/p/YOUR_PUBLIC_SHARE_TOKEN'
TIGO_TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TIGO_TMP_DIR"' EXIT

curl --silent --show-error --fail \
  --cookie-jar "$TIGO_TMP_DIR/cookies.txt" \
  "$TIGO_SHARE_URL" --output /dev/null

TIGO_WSS_JWT="$(python3 - "$TIGO_TMP_DIR/cookies.txt" <<'PY'
import http.cookiejar
import sys

jar = http.cookiejar.MozillaCookieJar(sys.argv[1])
jar.load(ignore_discard=True, ignore_expires=True)
print(next(cookie.value for cookie in jar if cookie.name == "wssJwt"))
PY
)"

curl --silent --show-error --fail \
  --cookie "$TIGO_TMP_DIR/cookies.txt" \
  --header "Authorization: Bearer $TIGO_WSS_JWT" \
  --header 'Accept: application/json, text/plain, */*' \
  --header "Referer: ${TIGO_SHARE_URL%/}/fleet/system/charts/index" \
  --get 'https://ei.tigoenergy.com/api/v4/data/aggregate' \
  --data-urlencode 'systemId=87406' \
  --data-urlencode 'view=gen' \
  --data-urlencode 'output=echart' \
  --data-urlencode 'type=bar' \
  --data-urlencode 'agg=month' \
  --data-urlencode 'start=2025-10-01' \
  --data-urlencode 'end=2026-09-30' \
  --data-urlencode 'reclaimed=true' \
  --data-urlencode 'outOfSync=false' \
  --output "$TIGO_TMP_DIR/monthly.json"
unset TIGO_WSS_JWT
```

This exact query returned HTTP 200, `dataAvailable: true`, and 12 points for
each of `Total`, `Solar Base`, and `Solar Reclaimed` in Europe/Amsterdam time.

### Reproduce with Python

The client uses only the Python standard library:

```python
import os

from tools.tigo.tigo_client import TigoShareClient, parse_aggregate

client = TigoShareClient(os.environ["TIGO_SHARE_URL"])
system_id = client.connect()
response = client.aggregate(
    start="2025-10-01",
    end="2026-09-30",
    aggregation="month",
)
chart = parse_aggregate(response)
print(system_id, chart.unit, chart.timezone)
for series in chart.series:
    print(series.name, series.points)
```

The preserved samples are small response fragments: system and A1 monthly
charts, an A1 minute excerpt, the panel layout, and a daily panel-energy
response. No large history export is committed.

## Incremental history dump

The dumper discovers the date range with production from the public calendar,
loads all optimizer IDs from the system inventory, and stores each API response
as compact gzip-compressed JSON. It skips stored chunks whose query parameters
match the request. Output under `tools/tigo/data/` is ignored by Git.

```bash
export TIGO_SHARE_URL='https://ei.tigoenergy.com/p/YOUR_PUBLIC_SHARE_TOKEN'
python3 -m tools.tigo.dump_history
```

The default aggregation is `min`, with one day per request, because longer
minute ranges were rejected. Each file is stored under
`tools/tigo/data/min/<node-id>/YYYY-MM-DD.json.gz`. After a refresh at
2026-11-30 15:32 UTC, the optimizer archive runs from 13 July 2023 through
30 November 2026 and covers 1,237 days × 20 optimizers = 24,740 optimizer-day
requests, with no missing calendar dates. The incremental run saved the 20
newest-day responses and skipped 24,720 matching stored chunks. The public API
marked all 20 responses for 30 November as available; each `solar-total`
series contains 1,440 minute slots, with positive samples from 08:20 through
16:27 local time at acquisition. This newest date is still a partial day and
must not be treated as a complete daily measurement. `dataAvailable` is a
day-level API flag, not evidence that every minute was reported. The updated
full-archive audit found 404,769 nulls among 17,713,480 modeled sun-up
optimizer samples (2.285%) and 185 optimizer-days without a numeric sun-up
sample; no timestamped Wi-Fi data was available to correlate with these gaps,
and none are filled. The
optional `min/system` archive is separate and incomplete: it currently has 46
early daily chunks (13 July–27 August 2023) and 28–29 November 2026, not
continuous system-minute coverage.
At the default two-second start-to-start interval, the request spacing alone
takes at least 12 hours 56 minutes. One observed A1 day compressed from 340 KB
to 22 KB; at that sample size, the full archive would be about 0.52 GB. Actual
responses and total runtime will vary.

The client applies the interval to every HTTP request, including initial page,
calendar, inventory, and API calls. It refreshes the public-share token once
after HTTP 401. Network errors and HTTP 408/5xx responses get at most three
retries, with waits of 15 seconds, 60 seconds, and 5 minutes. Other API errors,
including HTTP 429, stop the run without an automatic retry. Completed files
remain available and a rerun resumes by skipping exact matching queries. By
default, the newest day is refreshed when the end date is discovered from the
calendar.
Use `--start YYYY-MM-DD` to narrow the range, `--end YYYY-MM-DD` to pin its end,
`--aggregation hour` for system hourly series in calendar-month chunks,
`--aggregation month` for a much smaller export, `--include-system` to include
system totals beside optimizer data, or `--system-only` to archive system
series without issuing optimizer requests. `--refresh-latest` explicitly
refreshes the last chunk. `--delay` can increase the interval but cannot reduce
it below two seconds. The reconstruction accepts either the preserved sample
JSON or the compressed `data/month/system/` archive as its monthly comparison
source.

For `min`, `--include-system` applies to every requested day, not only the
newest one. If `min/system/` lacks the older day chunks, combining it with the
default full-history date span starts a long system-minute backfill. Omit
`--include-system` for a normal optimizer refresh. To refresh only one system
day, pass `--system-only --start YYYY-MM-DD --end YYYY-MM-DD --refresh-latest`.
For `hour`, `day`, or `month`, use `--system-only` with explicit bounds for the
desired period; those aggregations are chunked by calendar month or year.

## Rate limits and practical restrictions

No HTTP 429 or other rate-limit response was observed during the controlled
investigation, including 60 sequential panel-history requests at approximately
one request per second. This was not a stress test. At two seconds between
requests, the dumper sends at most 30 requests per minute in steady state,
sequentially with no parallel workers. Tigo's official API terms state a limit
of 100 requests per minute per account and also include a fair-use provision;
the terms' applicability to the undocumented public-share endpoints is unclear
and this rate does not guarantee that automated use will go unnoticed or be
considered acceptable. See [Tigo API Terms and Conditions](https://www.tigoenergy.com/api-terms-and-conditions).

The original public-share investigation did not need account credentials. A
later authenticated probe confirmed that the account does not add PV history or
the missing panel metrics, but it does expose equipment-status and inverter/CCA
metadata described above. The public view did not expose the hour-of-day
animation slider described in the account GUI; historical minute power is
available through the charts API, so a later HA prototype could build its own
time slider and panel animation from the verified layout and data.

## Files

- `tigo_client.py`: stdlib-only public-share session, request construction,
  inventory traversal, and response parser.
- `dump_history.py`: resumable gzip-compressed JSON history dumper.
- `tests/test_tigo_client.py`: offline parser, request, inventory, and chunking
  tests.
- `samples/`: compact sanitized API data and panel layout examples.
