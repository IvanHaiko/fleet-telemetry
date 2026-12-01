# ADR-0063: Value ranges and a no-scroll fleet table on the recording dashboards

**Status:** Proposed, 2026-12-01. Applies to the three dashboards of the
recording profile: *Fleet: recorded flights as virtual vehicles*
([ADR-0060](0060-recorded-flights-as-virtual-vehicles.md)), *Live PX4 SITL
session* ([ADR-0054](0054-live-sitl-recording-profile.md)) and the recording
view ([ADR-0052](0052-single-machine-recording-profile.md)). Checked by JSON
structure tests and in Grafana 13.2.4 at 1920 × 1080 on 2026-12-01.

## Problem

The dashboards showed every current value as plain text. An operator had to
read each number and know its limit to notice a low battery, a silent vehicle
or a failed check. Run health already had states (ADR-0056, ADR-0059), but the
panels did not color them.

The fleet *Vehicles* table had twelve columns. Grafana gives a column without
a width a minimum of about 150 px, so twelve columns needed about 1,800 px and
scrolled horizontally on a 1920-pixel screen once the navigation menu took
space. The panel was 7 grid rows high and showed about five vehicles of the
eight allowed. A boundary value in a hidden column or row could be missed.

## Decision

**Ranges.** Every current value with a defensible boundary gets Grafana
thresholds: red, amber, green, or a shorter scheme where only a failure
exists. Every state string gets a color through a value mapping that changes
only the color. Each range is recorded in
[dashboard ranges](../reference/dashboard-ranges.md) with its source: a PX4
parameter default read from the PX4 source, a MAVLink definition, a limit the
repository already enforces (`LIVE_LIMIT_MS`, the ADR-0056 thresholds), a
regulation, or a stated display default. Values without a defensible range
(altitude MSL, ground speed, pack voltage, counters, history charts) stay
uncolored, and the page says why.

The main choices:

- Battery remaining: red below 25 %, amber to 75 %, green from 75 %, as the
  maintainer specified. PX4's low, critical and emergency defaults (15, 7,
  5 %) lie inside red.
- Receipt and status ages: red from 3 s, where the views already mark a
  vehicle stale or unknown; amber from 2 s, one missed 1 Hz heartbeat.
- Height above home, red from 120 m (EU open category). The fleet table
  gains an *Above home* column from the existing `relative_altitude_m`
  column, because altitude MSL alone has no boundary; the live view colors
  that column of its *Latest positions* table. A separate live stat tile was
  tried and removed: seven tiles in one row cut off their titles.
- Ground speed: no range. A first draft used PX4's multicopter default
  `MPC_XY_VEL_MAX` (12 m/s) for amber and its 20 m/s maximum for red. A check
  against 359 recorded flights showed configured limits from 0.25 to 12 m/s
  and no sample at 12 m/s: the range would have shown every speed green,
  including vehicles far above their own limit.
- Height and speed were checked against those recorded flights; the
  reference page records the inputs, method and results.
- Run-health violations: red from one. Zero stays uncolored, because a check
  that has not run also counts zero; only the *state* column shows a pass.

**Missing values.** Grafana colors a missing value with the lowest threshold
step. Every colored field therefore maps `NULL` and `NaN` to grey *Unknown*,
and state columns use a transparent base step instead of Grafana's default
green. A test checks every colored field of the three templates.

**Fleet table.** Every column except *Refusal* gets a fixed width, 1,275 px
in total, with the unit in a short header. *Refusal* takes the remaining
width and shows `-` when there is no refusal. The panel is 13 grid rows high, enough for a header and ten
small rows. Colored cells use a background, so a boundary stands out in a
row of numbers. The map and the per-vehicle charts move below the table. A
test checks the widths and height.

**One definition.** The ranges live in
`runtime/flight_analytics/dashboards/display_ranges.py`. The fleet builder
imports it; the two hand-maintained templates carry the same values.

## Alternatives

**Split the table into two.** Two tables with six columns each would fit
without fixed widths, but a vehicle's values would sit in two places and the
operator would match rows by name. Fixed widths keep one row per vehicle.

**One stat panel per vehicle and value.** Stat panels show colors well, but
Grafana repeats panels by a dashboard variable. That needs a vehicle variable
and a query per panel, about 80 queries for eight vehicles against a
datasource with 24 concurrent queries (ADR-0056). The table is one query.

**A state timeline per value.** It shows history well but takes one panel row
per value, so all values of eight vehicles do not fit on one screen.

**Grafana alert rules.** Alerting notifies someone who is not looking, a
different requirement. ADR-0056 names the conditions to adopt an alerting
stack. These thresholds would then become its rules.

## Consequences

- No service, plugin or dependency is added. The flight check used a
  read-only script outside the repository. The SQL of the fleet table gains
  one column, `relative_altitude_m`, already in `fleet_state`. No run-health
  SQL changes. The live *Latest positions* table gets fixed widths for its
  long column names, so its ten columns fit without scrolling.
- Changing a range means changing `display_ranges.py`, the reference page and,
  for the live and recording views, the two JSON templates.
- Colors are judgments for the screen. They do not decide a run's health;
  `ops status` and ADR-0056 do.
- Rollback: restore the four template and builder files from the previous
  commit. Stored runs re-render the current templates through `ops view`,
  so no stored data changes.

## Visual check

On 2026-12-01 the three dashboards were opened in Grafana 13.2.4 under the
recording profile, in a 1920 × 1080 browser viewport with the navigation menu
docked. The fleet dashboard ran a fleet session of eight replayed recordings
(UAV-SEAD and PX4 samples); the live and recording views opened stored runs
through `ops view` (`live-s5-full-20261116-01`, `f09-s5-full-20261116-01`,
`x695-s2-drill-20261117-01`). Measured in the page:

- The fleet *Vehicles* table is 1,485 px wide and its content is 1,485 px:
  no horizontal or vertical scroll with eight vehicles. Every header fits;
  the first render clipped *Above home (m)* by 9 px and *Heartbeat age (s)*
  by 1 px, and the widths were raised to 125 and 130 px.
- The live *Latest positions* table needed 1,500 px of 1,475 before its
  widths were fixed; it now fits. The live run-health table and the
  recording view's tables fit.
- Colors render as declared: grey *Unknown* for missing values, amber for
  the 110 m flight and for batteries between 25 and 75 %, blue for ended
  players and completed pipelines, red for the ages of a stored run.
- The battery chart shows dashed lines at 25 % and 75 %.

Not checked: a screen without the docked navigation menu (more width, not
less), other browsers, and a vehicle row with a refusal. The fleet panel is
13 grid rows high, so ten rows fit by layout, but only eight were rendered.
The recording view's *Run health — why values stopped updating* panel errors
on runs recorded before its `source_progress` table existed; its SQL is
unchanged by this decision.
