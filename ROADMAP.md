# Tigo Energy integration roadmap

**Status snapshot:** 2026-11-29

This roadmap covers the Tigo Energy Home Assistant integration and its
read-only public-share history tooling. The current installation is system
87406 with 20 optimizers: A1-A8 and B1-B12. The work is limited to data made
available by the user's own Tigo public share or account. It does not bypass
authentication, write to Tigo, or change the Growatt integration.

## Current state

The public-share API has been reverse-engineered and independently reproduced.
The integration can use the public share without storing a Tigo password and
currently provides:

- system power and energy sensors;
- per-optimizer minute power, daily energy, and reclaimed-power sensors when
  that series is present;
- topology and panel devices with the A/B string mapping;
- an Energy Dashboard compatible lifetime production sensor;
- incremental current-day polling with night and unchanged-CCA skips; and
- backoff and throttling handling for cloud failures.

The authenticated account was compared with the public share. It adds useful
equipment-status and inverter/CCA diagnostics for this installation, but does
not extend the PV history or expose voltage, current, or RSSI values. The
public share remains sufficient for the production-history use case.

The standalone investigation client, samples, tests, dumper, and downloaded
history have been moved from the workspace-level `tools/tigo/` directory into
this repository at [`tools/tigo/`](tools/tigo/). The local archive currently
contains 24,720 compressed one-day optimizer responses through 29 November
2026 (about 522 MB), four system-level year chunks of monthly data, and 41
system-level month chunks of hourly data covering 2023-07-13 through
2026-11-29. The archive is ignored by Git and is not suitable for committing
as part of the integration repository.

The checked-in API findings and small sanitized samples remain in
[`tools/tigo/README.md`](tools/tigo/README.md). Run the history tool from this
repository root with `python3 -m tools.tigo.dump_history`.

## Verified data limits

- System 87406 and every optimizer expose PV generation and a base/reclaimed
  breakdown.
- The finest verified public resolution is one-minute average power.
- A one-day minute request is the largest confirmed successful chunk; longer
  minute ranges returned HTTP 400 during testing.
- The oldest verified production day is 2023-07-13. This is an observed
  history boundary, not a claim about undocumented retention guarantees.
- Hour, day, month, and year aggregations are available. One-day minute
  requests remain the largest verified `agg=min` chunk; longer minute ranges
  returned HTTP 400. The `agg=hour` endpoint accepts month-sized requests. Its
  41 archived system chunks cover 2023-07-13 through 2026-11-28; July 2023 and
  November 2026 have explicit partial request bounds. Ordered hourly labels
  reproduce the Europe/Amsterdam timeline, including the missing spring hour
  and both occurrences of the autumn hour. Across the 39 full months August
  2023–October 2026, native hourly sums differ from the existing monthly
  aggregates by at most 0.2 Wh. This cross-aggregation check does not establish
  physical completeness or make Tigo optimizer-side DC energy equivalent to
  Growatt inverter AC energy.
- The 2026-11-29 offline reconciliation of all 24,700 optimizer-day files finds
  17,800 numeric native system-hours with numeric optimizer-minute samples;
  every paired sum agrees within 1 Wh (maximum 0.003334 Wh). This includes
  6,101 partial-coverage hours, where agreement is endpoint consistency rather
  than proof that physical generation was fully observed. All 11,699 hours
  with 60 complete all-panel minutes match the separate complete-hour
  candidate at the same UTC timestamps. Two additional native numeric hours
  have no numeric panel-minute sample and are each below 0.1 Wh. All 11,839
  native null hours also have no numeric panel-minute sample; null remains
  unknown, not zero. Reproduction is documented in [`tools/tigo/README.md`](tools/tigo/README.md);
  the detailed household report is private and is not committed.
- String totals can be derived by summing the mapped optimizer series. No
  separate string-history download is needed.
- The API can lag the current clock. Null trailing minute values are expected
  while the CCA catches up, so the live coordinator uses a bounded trailing
  window.

## Roadmap

### 1. Keep the live integration read-only and reliable

- Keep public-share requests and authenticated requests behind the API client;
  do not add device writes.
- Preserve one shared coordinator and conservative request pacing. A historical
  backfill must never run from the normal Home Assistant polling loop.
- Add focused fixtures for delayed CCA data, missing series, reclaimed power,
  daylight transitions, and API errors.
- Continue to validate entity units, state classes, and monotonic lifetime
  energy against Home Assistant recorder/statistics expectations.

### 2. Define a durable history import path

The downloaded archive is an intermediate raw source. The DEV implementation
now promotes the usable system-total history to Home Assistant long-term
statistics, with the source and statistic ID retained in the metadata. The
raw minute archive remains separate from Recorder. The implementation follows
these rules:

1. Specify a versioned normalized record containing system/optimizer ID,
   string, timestamp, base power, reclaimed power, total power, source query,
   and API unit.
2. Make the importer idempotent. Re-running a period must not create duplicate
   states or replace a valid value with a null or an unverified aggregate.
3. Convert Tigo's Europe/Amsterdam labels explicitly, including DST and the
   repeated autumn hour. Store UTC timestamps where Home Assistant requires
   them while retaining the source timezone in provenance.
4. Use supported Home Assistant recorder or statistics ingestion mechanisms
   rather than writing private SQLite tables directly. The DEV importer uses
   `recorder/import_statistics`; raw
   minute panel states belong in Recorder, long-term statistics, or a separate
   compact archive based on database growth measurements.
5. Import system totals first, then add per-panel and derived string history
   after the duplicate, unit, and timestamp rules are proven.
6. Provide a dry-run report with period coverage, row counts, gaps, unit
   conversions, and conflicts before any database write. The DEV report also
   compares reconstructed local-month totals with the saved Tigo system-total
   monthly response.

### 3. Reconstruct gaps in other energy sources

The Growatt and P1 histories contain connection gaps around late 2025 and
early 2026. A separate offline tool derives strict all-optimizer complete-hour
candidates from the raw Tigo archive; this remains distinct from live
integration data. Previously validated rows are present in staging, while any
newly reconstructed rows require comparison and a controlled staging import.
No automatic gap filling, production backfill, or Energy preference change is
enabled.

The reconstruction must:

- identify the exact missing intervals independently in Growatt and P1;
- use Tigo system production as the source for PV generation and optimizer
  data only for panel/string analysis;
- fill missing intervals without overwriting raw Growatt, P1, or Tigo values;
- preserve a `reconstructed`/source marker and the source API query for every
  inserted period;
- handle Tigo base plus reclaimed power without double counting;
- align units, local-day boundaries, DST, and monthly totals; and
- compare reconstructed totals with Tigo monthly responses and all available
  inverter/P1 readings before exposing the result to the Energy Dashboard or
  EMS.

Acceptance requires a coverage report, conflict report, and a reversible
backfill export. No automation may use reconstructed data until those reports
have been reviewed.

### 4. Panel layout, animation, and derived shading indicators

The Tigo System View exposes panel coordinates, labels, daily panel energy,
sunrise/sunset, and timeline layers. A future Home Assistant dashboard can
animate the layout from stored minute data. The API did not expose an explicit
shade flag or verified panel-color threshold. A shading indicator therefore
must be a derived estimate based on output versus a clear-sky or comparable
panel baseline, and must show uncertainty rather than claim Tigo's proprietary
performance status.

Before implementing that dashboard, capture a representative layout fixture,
define the panel color scale, account for orientation, clouds, string effects,
and CCA lag, and compare the result with the authenticated GUI on known days.

### 5. Operational safeguards

- Keep the public share URL and account credentials out of source, samples,
  logs, diagnostics, and commits.
- Keep bulk history downloads resumable and bounded to one request per panel
  per day, with conservative pacing and retry handling.
- Monitor archive size and Home Assistant database growth before enabling any
  long-running importer.
- Keep the raw archive and normalized import reproducible so a future API or
  parser change can be audited.
- Do not enable historical backfill or gap reconstruction automatically in
  production.

## Latest checkpoint

**Latest-day history refresh — 2026-11-29 03:24 UTC:** refreshed the 21
optimizer/system minute-history chunks for the latest day exposed by the
public calendar (2026-11-28), with three-second request spacing. All chunks
parsed successfully; the new snapshot contains 90,720 chart points, and all
21 data payloads differ from the preserved pre-refresh copy. The previous 21
chunks are preserved privately under `.staging/energy-history/` with
owner-only permissions. The refreshed archive still spans 2023-07-13 through
2026-11-28 with 24,700 optimizer-day files and no missing calendar-day files.
The full minute audit counted 35,569,200 optimizer samples (17,784,398 null,
46,962 explicit zero, 17,737,840 positive). A complete offline reconstruction
produced 11,699 candidate hours through 14:00 UTC, four more than the previous
11,695-row candidate; the common 11,695 rows are unchanged. The new hours have
not been imported: `ha_staging.py status` currently detects unmanaged PID
152924 on port 8123 and rejects the staging config because legacy Growatt
power controls are enabled. The Tigo downloader/reconstruction test suite
passes (48 tests). No HA instance lifecycle action or inverter operation was
performed.

The refreshed solar-window audit finds 97.7196% numeric samples during core
sun-up, 16.7261% during twilight, and 0.0085% during astronomical night.
Relative to the prior audit, the refreshed November 28 data changed 7,661
daylight nulls into 7,658 positive and 3 zero samples; night counts were
unchanged, including 1,264 positive night samples. Daylight-null values still
cannot be assumed to indicate a failed download, and the positive night
samples remain unresolved.

**System-month refresh and reconstruction check — 2026-11-29 04:58 UTC:** the
2026 monthly system response was refreshed through 28 November. January through
October matched the prior snapshot; only the partial November point changed.
The previous response is preserved privately under `.staging/energy-history/`.
Across the 39 full months August 2023–October 2026, the strict all-optimizer,
all-60-minute reconstruction is below the Tigo monthly system total in every
month; its median absolute relative difference is 8.758%, with 11/39 months
within 5%. The worst month is December 2024 at 43.8841%. This difference does
not identify a physical loss, prove the Tigo aggregate's completeness, or
justify scaling or distributing a monthly residual across hours. The updated
reconstruction report now warns when monthly request bounds cover only part of
a calendar month. The current private output is
`.staging/energy-history/tigo-pv-month-refresh-coverage-report-20261129.json`;
an independent calculation from the raw month responses and hourly payload
reproduced all 39 full-month deltas. No statistic was imported into HA.

**Native system-hour archive and cross-validation — 2026-11-29 05:45 UTC:**
the existing downloader now chunks `agg=hour` requests by calendar month
(minute requests remain daily). A conservative, read-only run saved 41 system
chunks for 2023-07-13–2026-11-28, preserving exact query bounds; the two
boundary chunks are partial. An offline timeline check verified every label
against `Europe/Amsterdam`: spring-transition months have 743 hours and
autumn-transition months 745, with the repeated local `02:00` retained in
order. For all 39 full months, the sum of numeric hourly `solar_total` values
matches the independent system-month archive within 1 Wh (maximum difference
0.20 Wh; median absolute difference 0.05 Wh). A full December 2024 comparison
also found all 305 numeric hourly values within 1 Wh of sums from the 20 raw
optimizer-minute streams, although only 116 of those hours had 60 complete
minutes across all optimizers. This indicates the native hourly aggregate
retains observed energy excluded by the strict complete-minute rule; it does
not prove physical completeness or identify the meaning of nulls. The new
archive is a candidate for a separate DC-history evaluation, not an HA import
or an AC conversion factor. The Tigo suite passes 67 tests; Ruff lint and
`git diff --check` pass. No Home Assistant history or Energy preference was
changed. The reproducible private audit is
`.staging/energy-history/tigo-native-hour-aggregate-audit-20261129.json`.

## Follow-up — staging status and complete-hour candidate — 2026-11-29 17:28 UTC

The staging launcher now reports a managed Core 2026.11.3 process (PID
564890) with `config_valid: true`; this supersedes the earlier unmanaged and
invalid status in the 2026-11-29 05:45 checkpoint. The strict complete-hour
candidate dry-run validates 11,699 rows through 2026-11-28 14:00 UTC. All
11,695 rows already in `tigo:solar_production_complete_hours` match exactly;
only four rows (11:00–14:00 UTC) are missing. These hours already exist in
the Energy-selected `tigo:solar_production_native_hourly` statistic, with
at most 0.00334 Wh difference. The diagnostic complete-hour statistic was
not imported because the selected native series already covers those hours
and the four rows do not affect Energy totals. No Energy preference or
production data was changed.

The earlier staging-ownership blocker is therefore resolved for future
imports, but these four optional diagnostic rows are not a migration gate.
Continue the physical optimizer-roster and Growatt Epv-semantics review; do
not infer AC production from the optimizer-side statistics.

**Next:** resolve staging process ownership/configuration and review the
candidate-to-existing-statistic differences before importing. Evaluate the
native system-hour candidate's null/coverage semantics against minute and
staging histories, then compare with Growatt Epv/AC without assuming
equivalence. Separately verify the physical panel roster and Growatt Epv
semantics. No production backfill or automatic gap reconstruction is enabled.
