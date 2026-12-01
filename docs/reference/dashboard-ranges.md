# Dashboard value ranges

The recording-profile dashboards color each current value so that an operator
sees a boundary value without reading every number
([ADR-0063](../adr/0063-dashboard-value-ranges.md)). This page lists every
range, its unit and where it comes from. The definitions live in
[`display_ranges.py`](../../runtime/flight_analytics/dashboards/display_ranges.py);
`build_fleet_live.py` writes them into the fleet template, and
`live-sitl.json` and `recording-stream.json` carry the same values.

Rules that hold for every colored value:

- A missing value (SQL `NULL` or `NaN`) shows grey **Unknown**. It is never
  green and never takes the color of the lowest range. A test checks this for
  every colored field of the three templates.
- Colors never change a value, its unit or its text. State mappings set a
  color only.
- A state that has no declared color stays uncolored, not green.
- Units are in the column header or the panel unit.
- *Display default* means a value chosen for the screen, not taken from a
  standard or an autopilot parameter. Change it in `display_ranges.py` and on
  this page together.

Amber is Grafana's `orange`; unknown is grey `#808080`.

## Numeric ranges

| Value | Where shown | Unit | Red | Amber | Green | Source |
| --- | --- | --- | --- | --- | --- | --- |
| Battery remaining | fleet *Battery (%)*, fleet battery chart (dashed lines), live *Battery remaining* | % (fleet), fraction 0–1 shown as % (live) | < 25 % | 25–75 % | ≥ 75 % | Display default set by the maintainer. PX4 defaults lie inside red: `BAT_LOW_THR` 0.15 ("reported as low"), `BAT_CRIT_THR` 0.07 ("commonly will trigger Return"), `BAT_EMERGEN_THR` 0.05 ("commonly will trigger landing"), all unit `norm`, from `src/lib/battery/module.yaml`. Red therefore starts ten points before PX4 reports the battery low. |
| Heartbeat (source receipt) age | fleet *Heartbeat age (s)*, live *Source receipt age* | s | ≥ 3 s | 2–3 s | < 2 s | Red: the live and fleet views mark a vehicle *stale* when no heartbeat arrived in the last 3,000 ms (`LIVE_LIMIT_MS`, [ADR-0047](../adr/0047-continuous-local-position.md)). Amber is a display default: one missed heartbeat at the 1 Hz rate that the [MAVLink heartbeat service](https://mavlink.io/en/services/heartbeat.html) gives as typical; MAVLink treats four or five missed heartbeats as a disconnection. |
| Collector age, serving age | live *Collector age*, *Serving age* | s | ≥ 3 s | 2–3 s | < 2 s | Red: the live view reports *unknown* connection when the gateway status or serving progress is older than 3,000 ms (`LIVE_LIMIT_MS`). The gateway writes its status every 0.5 s, so amber at 2 s is a display default with margin. |
| Battery and state receipt age | live *Latest positions* `battery_receipt_age_ms`, `state_receipt_age_ms` | ms | ≥ 3,000 | 2,000–3,000 | < 2,000 | Red: an association older than 3,000 ms is *stale* (`max_receipt_age_ms`, [ADR-0056](../adr/0056-run-health-without-a-monitoring-stack.md)). Amber as above. |
| Height above home | fleet *Above home (m)*, live *Latest positions* `relative_altitude_m` | m | ≥ 120 m | 100–120 m | < 100 m | Red: the open-category height limit of 120 m in Commission Implementing Regulation (EU) 2019/947. Amber is a display default; in the [recorded flights](#check-against-recorded-flights) it marks only flights that hold within about 20 m of the limit. The value is MAVLink `GLOBAL_POSITION_INT.relative_alt`, height above the home position, which equals height above ground only over flat terrain at home level. |
| F09 matched battery age | recording *Battery association quality* `max_battery_age_s` | s | > 1 s | — | ≤ 1 s | A matched association is at most 1 s old, inclusive (F09 `max_age_us`, ADR-0056). A larger value is a quality violation. |
| Run-health violations | *Run health* `violations` on the recording and live views | count | ≥ 1 | — | — | Any violation of a contract rule fails the check (ADR-0056). Zero stays uncolored: a check that has not run also counts zero, so only the *state* column shows a pass. |

### Values shown without a range

| Value | Why there is no range |
| --- | --- |
| Altitude MSL | Its meaning depends on the terrain and the site, which the telemetry does not carry. Height above home carries the altitude boundary. |
| Horizontal ground speed | A vehicle's speed limit is its own PX4 parameter `MPC_XY_VEL_MAX`, which MAVLink telemetry does not carry. In the [recorded flights](#check-against-recorded-flights) it ranged from 0.25 to 12 m/s, and no sample reached 12 m/s, the PX4 multicopter default. A fleet-wide range at that default would show every recorded speed green, including a vehicle configured for 0.3 m/s flying at 3.6 m/s. |
| Battery voltage | It is pack voltage, and the cell count is not in the telemetry; PX4's own default `BAT1_N_CELLS` is 0, *unknown*. A per-cell range (PX4 defaults `BAT1_V_EMPTY` 3.6 V and `BAT1_V_CHARGED` 4.2 V) cannot be applied without it. The remaining-battery percentage, which PX4 estimates from voltage and current, carries the battery boundary. |
| Battery current, land-detector and commander codes, association ages over time | Shown as history on the recording view's XY charts; ranges color current values, not history. The raw codes stay undecoded. |
| Logical positions, pipeline offsets and counts | Counters, with no good or bad value. |
| GPS fix type and satellite count | Not shown on the recording-profile dashboards: the fleet and live views read `GLOBAL_POSITION_INT`, a filtered estimate, and the F09 serving schema has no fix field. A fix of at least 3 already gates live position display ([live PX4 guide](../guides/live-px4-mavlink.md)). |
| `written` time of *Run health — why values stopped updating* | Shown as relative time. Coloring it needs the current time in SQL, which the dashboard queries do not use; the *explanation* column carries the color. |

## Check against recorded flights

The height and speed choices were checked on 2026-12-01 against recorded
PX4 flights that the fleet dashboard can replay. Inputs: the three largest
logs annotated *Normal* in each date folder of the local UAV-SEAD copy
(CC BY 4.0) and the PX4 sample logs of the fleet source inventory. 359
distinct logs flew at least 30 s, 18.4 flight hours in total. Every
vehicle was a multicopter: 329 logs with `MAV_TYPE` 14 (octorotor) and 30
with `MAV_TYPE` 2 (quadrotor).

Method: a read-only standard-library ULog reader outside the repository took
`vehicle_local_position` samples while `vehicle_land_detected.landed` was
false. Height above home is `-(z - home_position.z)`, as PX4 fills
`relative_alt`. Logs without `home_position` used the last landed `z`.
Ground speed is `hypot(vx, vy)`, as in `GLOBAL_POSITION_INT`.

| Measure | Result |
| --- | --- |
| `MPC_XY_VEL_MAX` in the logs | UAV-SEAD: 0.25–0.35 m/s in 285 logs, 1–12 m/s in 67; PX4 samples: 3–12 m/s in 7 |
| Highest ground speed in any log | 9.5 m/s; median of the per-log maxima 0.4 m/s in the 285 logs limited to at most 0.35 m/s and 1.9 m/s in the 74 logs limited to 1–12 m/s |
| Logs with any sample at or above 12 m/s | 0 |
| Logs with a limit of at most 0.35 m/s whose 99th-percentile speed exceeds it | 238 of 285; the limit applies to velocity-controlled modes only |
| Logs with a height reference | 158 |
| Highest height above home | 110.1 m, one flight holding about 110 m; next 96.7 m; median of the per-log maxima 3.1 m |
| Logs at or above 100 m / 120 m | 1 / 0 |

Height keeps its range: 120 m is a legal limit rather than a fleet habit,
and amber marks the one flight that held 10 m below it. Speed has no range,
for the reason in the table above. A per-vehicle speed range would need each
vehicle's `MPC_XY_VEL_MAX`, for example from MAVLink `PARAM_VALUE` or the
ULog parameters, carried into `fleet_state`.

## State colors

| State field | Green | Amber | Red | Blue (informational) | Grey (unknown) |
| --- | --- | --- | --- | --- | --- |
| Connection (fleet, live) | `observed` | — | `stale` | `ended` | `unknown` |
| Player (fleet) | `running` | `paused`, `stopped` | `failed` | `starting`, `ended` | — |
| Pipeline status (recording) | `running` | `paused`, `stopped` | `failed` | `completed` | — |
| Gateway status (live) | `running` | `stopped` | `failed` | `completed` | — |
| Run-health state | `ok` | `warn` | `fail` | — | `unknown` |
| Live association (`battery_status`, `state_status`) | `receipt_ordered` | `stale` | — | — | `unknown_after_restart`, `none` |
| Recorded association (F09) | `matched` | `stale`, `rejection_gap`, `recording_gap` | — | — | `before_first` |
| Why values stopped updating | `advancing` | `replay_paused`, `archive_behind`, `serving_behind` | `source_silent` | `completed`, `replay_waiting`, `replay_ended` | `unknown` |
| Armed (fleet) | — | — | — | `armed` | `unknown` |
| Refusal (fleet) | — | — | any refusal | — | — |

Blue marks a normal state that still needs attention to interpret, such as an
ended replay. A stale connection is red because the vehicle has gone silent;
for a paused replay player the *Player* column shows the reason in amber.

## Fleet table layout

The *Vehicles* table shows every vehicle and every column without horizontal
scrolling on a 1920 × 1080 screen. The panel is 13 grid rows high, enough
for a header and ten small rows, which covers the eight-vehicle bound of
[ADR-0060](../adr/0060-recorded-flights-as-virtual-vehicles.md). Every
column except *Refusal* has a fixed width, 1,275 px in total; *Refusal*
takes the rest of the row, shows `-` when there is none and a long code
truncated, in red. Headers carry the units. A test checks the widths and
height. The map and the per-vehicle charts sit below the table. In Grafana
13.2.4 at 1920 × 1080 with the navigation menu docked, the table is 1,485 px
wide and showed eight vehicles without scrolling
([visual check](../adr/0063-dashboard-value-ranges.md#visual-check)).
