# Tigo Energy integration roadmap

**Status snapshot:** 2026-09-20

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
contains 23,280 compressed one-day optimizer responses (about 493 MB). The
archive is ignored by Git and is not suitable for committing as part of the
integration repository.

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
- Hour, day, month, and year aggregations are available. Monthly production
  from October 2025 onward is preserved in the investigation README and
  sample responses.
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

The downloaded archive is an intermediate raw source. The target is for the
usable Tigo history to become Home Assistant history in the normal database,
with provenance retained in the import metadata. Design and implement this in
small steps:

1. Specify a versioned normalized record containing system/optimizer ID,
   string, timestamp, base power, reclaimed power, total power, source query,
   and API unit.
2. Make the importer idempotent. Re-running a period must not create duplicate
   states or replace a valid value with a null or an unverified aggregate.
3. Convert Tigo's Europe/Amsterdam labels explicitly, including DST and the
   repeated autumn hour. Store UTC timestamps where Home Assistant requires
   them while retaining the source timezone in provenance.
4. Use supported Home Assistant recorder or statistics ingestion mechanisms
   rather than writing private SQLite tables directly. Decide whether raw
   minute panel states belong in Recorder, long-term statistics, or a separate
   compact archive based on database growth measurements.
5. Import system totals first, then add per-panel and derived string history
   after the duplicate, unit, and timestamp rules are proven.
6. Provide a dry-run report with period coverage, row counts, gaps, unit
   conversions, and conflicts before any database write.

### 3. Reconstruct gaps in other energy sources

The Growatt and P1 histories contain connection gaps around late 2025 and
early 2026. Reconstructing solar production from the Tigo archive is a future
work package; it is deliberately not performed by the current integration or
this move.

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

## Next checkpoint

The next implementation step is a design-only importer prototype that reads a
small archived period, emits a dry-run coverage report, and exercises timestamp,
unit, deduplication, and provenance rules. It must not write to the production
Home Assistant database until the ingestion mechanism and database growth have
been tested in the DEV instance.
