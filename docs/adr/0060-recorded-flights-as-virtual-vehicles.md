# ADR-0060: Recorded flights as virtual vehicles over MAVLink

**Status:** Proposed, 2026-11-17. The [two-vehicle run](#first-step-run-2026-11-17)
and [four-file demonstration](#four-file-demonstration-2026-11-17) ran the same day.
Extends the live source of
[ADR-0054](0054-live-sitl-recording-profile.md) from one PX4 SITL to several
MAVLink vehicles. The ULog replay of
[ADR-0057](0057-registered-recordings-in-the-integrated-path.md) and
[ADR-0058](0058-admission-by-mapping-profile.md) stays unchanged and remains
the only path with exact content reconciliation against a prepared reference.

## Problem

The maintainer wants a fleet monitor that can show recorded flights now and
connect a physical PX4 later through the same input. The intended
demonstration starts the profile once, replays three ULog files chosen at
random as three vehicles, adds a fourth while the others run, and pauses one
of them while the rest keep updating.

The current paths cannot do that:

- **File replay admits too little.** ADR-0058 admits a file only when its
  layout digests and firmware match a reviewed profile. Of the 3,989 distinct
  local ULog files, 5 replay; the rest are refused although the format
  describes its own structure.
- **One source per run.** The recording profile runs one recording or one
  live session per Docker engine; the live gateway admits one configured
  system and component, and the association, the `live_state` view and the
  dashboard assume one vehicle.
- **Two input paths.** A file replay and a live drone use different
  contracts, so a file demonstration exercises nothing a physical vehicle
  will use.

A survey of the local corpus on 2026-11-17 (every distinct `.ulg` file under
`.local-discovery/`, instance 0, non-empty subscriptions) shows that the
format variation that matters is small:

| Capability | Topic and fields | Subscriptions |
| --- | --- | --- |
| Position estimate | `vehicle_global_position` `lat`, `lon`: double degrees; `alt`: float metres | 141 |
| GPS position | `vehicle_gps_position` / `sensor_gps` `lat`, `lon`: int32 1e-7 degrees; `alt`: int32 mm | 273 |
| GPS position | `vehicle_gps_position` / `sensor_gps` `latitude_deg`, `longitude_deg`, `altitude_msl_m`: double | 12 |
| Battery | `battery_status` `voltage_v`, `current_a`, `remaining` (float) with optional `voltage_filtered_v`, `discharged_mah`, `connected` | 3,980 |
| State | `vehicle_status` `arming_state`, `nav_state` (uint8); `vehicle_land_detected` `landed`, `maybe_landed` (bool) | 3,968 |

300 files have a geographic position; 3,689 (mostly the 2018 UAV-SEAD indoor
set) have only `vehicle_local_position`. 141 of the 300 have a non-empty
`vehicle_global_position`, including F09, F07, F03 and the two admitted Flight
Review logs; the other 159 have only a GPS position. The median duration of files with a position is
46 s (10th percentile 11 s, 90th 158 s).

Field names and types identify units unambiguously. Enumerations do not:
ADR-0057 found `arming_state` and `nav_state` codes whose meaning changed
between firmware versions under identical field names and types.

## Decision

### Three boundaries

1. **The player knows ULog; the gateway knows MAVLink.** A new replay player
   reads a file, converts the fields it can interpret and sends MAVLink 2
   packets over UDP to the existing gateway at the pace of the recording.
   Everything from the UDP input to the browser is the path a physical PX4
   will use. A radio link and a physical vehicle remain separate checks.
2. **Each vehicle shows what its file supports, and nothing invented.** A
   value the player cannot derive from a reviewed field signature is
   declared unavailable and arrives in SQL as null. The heartbeat that the
   player sends to show the virtual vehicle is reachable is kept apart from
   any state recorded in the flight.
3. **A vehicle joins without a restart or dashboard edit.** The gateway,
   association, serving and dashboard keep their state per vehicle; the
   dashboard lists vehicles from SQL.

### Player

`runtime/continuous/replay_player.py` runs on the worker image in the
archive container's network namespace, like every worker, and sends to the
gateway on loopback. It uses pymavlink from the retained package directory
that the gateway already mounts; nothing is downloaded or installed. The pure
planning (`telemetry/ulog_replay.py`, `telemetry/ulog_samples.py`) has no
network. `python -m runtime.recording.fleet` starts a session without a
simulator and adds, pauses, resumes and removes one player per file while it
runs (`start`, `add`, `pause`, `resume`, `remove`, `status`, `complete`,
`verify`); `ops status`, `collect` and `stop` work on the session as on a
live one.

- **Structure.** The file must be `complete` under the
  [inventory](0058-admission-by-mapping-profile.md#offline-inventory-step-1)
  structural policy and within the ADR-0058 admitted limits (128 MiB,
  2,500,000 frames). Values are decoded only for the fields of the signature
  table below, with the bounded layout decoding the inventory already uses.
- **Field signatures.** A capability is available when its topic has
  instance 0, samples and exactly one of these signatures:

  | MAVLink output | Source, in order of preference | Conversion |
  | --- | --- | --- |
  | `GLOBAL_POSITION_INT.lat/lon` | `vehicle_global_position` `lat`, `lon` double; else GPS `latitude_deg`, `longitude_deg` double; else GPS `lat`, `lon` int32 | degrees × 10⁷ rounded half to even; int32 copied |
  | `GLOBAL_POSITION_INT.alt` | the same topic's `alt` float m, `altitude_msl_m` double m or `alt` int32 mm | to mm |
  | `GLOBAL_POSITION_INT.relative_alt` | `home_position` `alt` float, only for a metre-based position and a home recorded before the first replayed position | position altitude minus home altitude, mm |
  | `GLOBAL_POSITION_INT.vx/vy/vz` | `vehicle_local_position` `vx`, `vy`, `vz` float m/s at the nearest preceding native time | to cm/s |
  | `SYS_STATUS` battery | `battery_status` `voltage_v`, `current_a`, `remaining` | V to mV, A to cA, fraction to percent |
  | `HEARTBEAT` armed flag | `vehicle_status.arming_state` uint8 | 1 disarmed, 2 armed (the codes ADR-0057 found stable); one other code in the replayed interval makes armed unavailable for the whole file |
  | `HEARTBEAT.custom_mode` | not sent in the first step | the navigation mode needs a reviewed `nav_state` to PX4 custom-mode table per firmware; until then mode is unavailable for every file |

  The position estimate is preferred because a physical PX4 fills
  `GLOBAL_POSITION_INT` from it; the GPS signatures serve files without an
  estimate. A value outside the MAVLink field range makes that sample
  unavailable, never clamped.
- **Unavailable values.** Where MAVLink defines a sentinel (`SYS_STATUS`
  voltage `UINT16_MAX`, current and remaining `-1`; `hdg` `UINT16_MAX`), the
  player sends it. Where it defines none (`relative_alt`, `vx/vy/vz`, the
  armed flag, `custom_mode`), the player sends zero and the source
  declaration below marks the field unavailable; serving writes null.
- **Rate.** Position at most 5 Hz, battery and state at 1 Hz, the declared
  stream of ADR-0054. The selected sample is the first one at or after each
  200 ms (position) or 1 s (battery, state) boundary of the file's native
  time, so the sequence depends only on the file.
- **Time.** `time_boot_ms` is the native microsecond timestamp divided by
  1,000, rounded down. Two selected position samples in one millisecond keep
  the first.
- **Pace and control.** Packets go out at 1x native time. A pause stops all
  packets of that vehicle, the availability heartbeat included, so the
  vehicle goes *stale* exactly as a silent physical one would. End of file
  stops the player and is recorded as `ended` in its status file, which
  ADR-0059 reports as `replay_ended` rather than `source_silent`.
- **Ledger.** For every position it sends, the player records the
  measurement identity and a hash of the native fields. The ledger is evidence
  for loss detection, not an input to the pipeline; it holds no coordinates.

### Source declaration and system IDs

Before its first packet the player claims a free MAVLink system ID (2 to
250; 1 stays for a physical or SITL vehicle) by creating `system-<n>.claim`
exclusively in the session's `players/` directory, then writes its
declaration there. The gateway rereads the directory on every status tick and
when a packet arrives from an unknown system, and admits a system only when a
valid declaration exists for it. Example v2 declaration:

```json
{"kind": "ulog-replay", "system": 3, "component": 1,
 "source_id": "sha256:…", "label": "ULog d8a1f180",
 "vehicle": "ulog-d8a1f18026a781ee", "firmware": "46a12a09…",
 "position_topic": "vehicle_global_position",
 "mapping_version": "ulog-replay-plan-v2", "velocity_from_boot_ms": 86459,
 "available": {"relative_alt": true, "velocity": true, "battery": true,
               "armed": true, "mode": false}}
```

The declaration is the `source` scope of every event that vehicle publishes,
so the archive holds it with each event and a recomputation from the archive
sees exactly what Flink saw; no separate declaration event is needed. A
declaration may not change while the session runs, and a file can be declared
once. Packets from an undeclared system are captured with their IDs and
counted, never published. A SITL vehicle keeps its run-configuration scope.

### Contract and identity

An event from a replay source carries the profile
`mavlink-vehicle-event-v1`, a new major profile because its source scope and
identity recipe differ. Events from a SITL source keep `px4-live-event-v1`
unchanged, so stored runs and new SITL runs read as before; nothing is
migrated.

- **Replay position identity:** a hash of the profile name, the file's
  `source_id` and `time_boot_ms`. The system ID is a session assignment and
  is not part of it, so replaying a file twice, in any run or under any system
  ID, yields the same measurement IDs, and query deduplication collapses them.
- **Live position identity:** unchanged from ADR-0045 (boot session, system,
  component, `time_boot_ms`).
- **Battery and state:** observation identities by gateway epoch and capture
  sequence, as in ADR-0054. A replayed battery or state value is still
  received as a timeless MAVLink packet; the player's native time is not
  carried through, because a physical vehicle would not supply it either.

### Fleet state downstream

- The gateway keeps packet sequence, loss, receipts, heartbeat age,
  boot-time order and refusal per system; one vehicle's refusal stops only
  that vehicle. Its status file lists every vehicle.
- `FleetRuntime` (`telemetry/fleet_runtime.py`) keeps one ordered lane with a
  contiguous input offset and one ADR-0054 `LiveRuntime` per vehicle, so a
  position is associated only with the same vehicle's latest battery and
  state. Flink, serving's recomputation and the archive-only rebuild all use
  it. A replay's values the declaration marks unavailable, and the player's
  own heartbeat system status, become null in the fact.
- SQL adds vehicle columns to the facts, a `vehicles` table written from each
  gateway snapshot and the players' status files, and a `fleet_state` view
  with *observed*, *stale*, *unknown* and *ended* per vehicle.
- The dashboard (`fleet-live.json`, generated by `build_fleet_live.py`) lists
  vehicles from SQL in a table, a map with every track and per-vehicle
  altitude and battery series. Every replay row says "replay of recording".
  Column widths, value ranges and colors follow
  [ADR-0063](0063-dashboard-value-ranges.md).
- Metrics stay without vehicle labels; per-vehicle values are in SQL and the
  access-controlled run evidence.

### Bounds

The ADR-0054 session bounds stay: 50,000 deliveries and the gateway lifetime.
Four players at the declared rates publish about 28 events per second, about
30 minutes inside the delivery bound. At most 20 concurrent vehicles
(raised from 8 by the measured run of 2026-12-14 below). F09 (39 minutes)
therefore plays a declared interval in a demonstration, not the complete
flight. Raising the bounds again needs another measured resource run.

## Alternatives

- **Widen ADR-0058 file admission and replay several files in one recording
  run.** It keeps exact reconciliation against a prepared reference, but a
  file demonstration would exercise nothing a physical vehicle uses, and
  every additional source would need a prepared bundle before the run.
- **Accept a file only when its firmware is reviewed (ADR-0058).** Correct
  for every value, but 5 of 3,989 local files play. Field signatures give
  units; only enumerations need firmware evidence, and those stay
  unavailable without it.
- **Interpret every recorded topic.** Out of scope, as in ADR-0058.
- **Send the replayed native time in a custom MAVLink message.** It would
  keep battery and state timed for replays, but a physical vehicle never sends
  it, so the dashboard would behave differently for the two kinds of source.
- **Derive identity from the system ID.** The ID is assigned per session, so
  the same file would get new measurement IDs in every replay.

## Consequences

Any complete ULog file within the limits can be added as a vehicle; a file
without a position appears in the fleet table without a track, and one without
a battery shows battery unknown. Local-position-only files (3,689 local ones)
need `LOCAL_POSITION_NED` and a local-frame view; that is a later step.
ArduPilot and other autopilots stay refused by the gateway until their
`HEARTBEAT` and mode encoding are reviewed.

Replays through MAVLink lose precision against the file replay: milliseconds
instead of microseconds, millimetres and centivolts, timeless battery and
state. The ADR-0057/0058 file replay remains the path for exact analytics.

Rollback: stop the session; the `px4-live-event-v1` path and stored runs are
unaffected, and nothing deletes retained captures or archives.

## Acceptance of the first step

On one live session of the recording profile:

1. Start the session; `add-vehicle` F09. Its track advances on the map.
2. While F09 plays, `add-vehicle` F03. A second vehicle appears in the
   fleet table and map without a restart or dashboard edit.
3. Pause F09 for a declared interval longer than the 3 s staleness limit.
   F09 shows *stale* with its last receipt age; F03 stays *observed* and its
   track keeps advancing. Resume F09; it returns to *observed*.
4. F03 reaches the end of its file and shows `ended`, not `source_silent`.
5. `fleet verify` passes: per vehicle, SQL facts equal the archive
   recomputation, and the replay positions in SQL equal the positions in the
   player's ledger by identity and content, with no capture gap.
6. Offline: a synthetic file built with `tests/ulog_binary.py` with only an
   int32 GPS signature and no battery plays with battery unknown; one with an
   arming code other than 1 and 2 shows armed unavailable, and mode is
   unavailable for every file.

Then: extend signatures to the most frequent unsupported variants of the
local corpus, and run the declared demonstration with 3 to 4 files chosen at
random in advance from those with a position.

## First step run, 2026-11-17

Run `fleet-s1-20261117-01` on one machine, with `runtime.recording.fleet`:

| Step | Observed |
| --- | --- |
| Start without a simulator | Profile, job, workers and gateway ready in 43 s |
| Add F09, interval 86.459 s to 686.459 s of native time | Published within 18 s; 2,999 positions, 601 battery summaries and 601 heartbeats planned |
| Add F03 while F09 played | Second row in `fleet_state` 10 s later; separate batteries (15.4 V and 24.0 V) |
| Pause F09 for 22 s | F09 *stale* at +8 s and +16 s, receipt age 9.0 s and 17.4 s, positions held at 159; F03 *observed*, positions 102 → 152 → 194 |
| Resume F09 | *observed* again 6 s later |
| F03 end of file | *ended*, all 648 planned positions in SQL, current values hidden |
| `complete`, `verify` | passed |

`verify` checked: capture covered, no MAVLink sequence loss for either sender,
SQL fact hash set equal to the archive-only recomputation (3,647 facts from
5,111 deliveries), zero logical repeats, the 1,464 battery and state events
untimed, association statuses as receipt order implies, and each player's
ledger equal to its vehicle's archived positions (2,999 and 648; none missing
or extra). The three `stale` associations are F09's first positions after the
resume, whose last battery and state receipts were older than 3 s.

The dashboard was checked in a signed-in browser. Its first version failed in
every panel: it asked for larger read limits than the read-only Grafana user
may set. It now uses the limits of the other dashboards, verified with both
vehicles drawn. Grafana did not pick up the changed dashboard file on this
Windows bind mount until its container restarted.

Not checked in this step: mode for any file, three or more vehicles, a file
refused by the planner through `add`, a player or gateway restart in a fleet
session, the session bounds, and the files of the 3,689 local logs without a
geographic position.

## Four-file demonstration, 2026-11-17

Run `fleet-demo-20261117-01` selected four of the 300 distinct local ULogs
with a non-empty instance-0 position topic. The selection record gives seed
`20261117` and method `random.Random(seed).sample(sorted(pool), 4)`. Grafana
showed four observed players together. The capture and archive contained 491
deliveries, including 335 positions, 78 heartbeats and 78 battery summaries.
The four position ledgers matched 25, 54, 125 and 131 archived positions.
All 335 SQL facts matched the archive rebuild, with zero logical repeats and
zero detected MAVLink sequence gaps. The eight original verification checks
passed. This run used the original mapping and one gateway epoch. Pause and
resume were exercised in the earlier two-vehicle run.

## Corrections after the demonstration

- The `ulog-replay-plan-v2` declaration carries the boot millisecond of the
  first transmitted position with a preceding velocity sample. Earlier GPS
  positions retain their coordinates and show unknown speed. Until a
  mapped arming sample reaches a scheduled heartbeat, the player reports
  its own initialization state (`MAV_STATE_UNINIT`). That heartbeat counts
  for link health and produces null armed and base-mode values. A recorded
  zero velocity and a recorded disarmed state remain visible.
- Verification compares the union of vehicles in declarations, archived
  events and player ledgers. Every vehicle needs all three. Archived untimed
  events and an empty position ledger cover a player without GPS.
- Altitude and battery use the selected inclusive receipt-time range and
  return the latest sample in each of at most 512 buckets per vehicle.
  Equal receipt times are ordered by input offset. A null last value remains
  null. At eight vehicles the queries stay within the 4,096-row reader budget.
  (Superseded on 2026-12-14: the bucket count is 4,096 divided by the vehicle
  bound, 204 at 20 vehicles; see the twenty-vehicle run.)

Use a fresh fleet run with matching player, gateway, processing and serving
code for v2. Retained v1 runs reconstruct with their original mapping and
hashes. To obtain corrected historical values, replay the source file in a
fresh run. To roll back, start a new run with the previous revision. The
four-file counts above are historical evidence from before these corrections.

The v2 planner and receipt-ordered runtime also replayed the same four source
files offline: 491 events and 335 position facts, with the same per-vehicle
counts as the original run. This check covered decoding and processing only.
To reproduce the targeted regressions from the repository root:

```sh
python -m pytest -q tests/test_ulog_replay.py
python -m pytest -q tests/test_recording_health.py::test_fleet_chart_range_keeps_last_sample_for_every_vehicle
```

The first command checks the unknown-to-recorded transitions, retained v1
behavior and missing ledger detection. The second ran both dashboard SQL
queries in the pinned local ClickHouse image on 32,808 synthetic receipts.
Each query returned 4,000 rows for the selected range, including every
vehicle's last sample. (The test was renamed and sized by the vehicle bound
on 2026-12-14.) This SQL check requires access to the cached image.

## Twenty-vehicle run, 2026-12-14

Purpose: raise the vehicle bound from 8 to 20 with a measured run, and
exercise recovery with many vehicles. One machine: Docker Engine 29.9.2,
22 CPUs and 21.5 GiB available to Docker.

**Selection.** A survey planned every local `.ulg` file (4,272 files, 118
refused by the planner, 299 distinct files with a geographic position: 137
double-degree estimates, 162 int32 1e-7-degree GPS fixes). Twenty were
chosen: the F09 cut, four PX4 Flight Review logs, the longest int32
UAV-SEAD flight, and seven flights of each encoding drawn with
`random.Random(20261214)` from the UAV-SEAD flights of at least 120 s, so that
every vehicle overlaps the others. They span 8 firmware revisions,
129--703 s and 29,090 deliveries (58 % of the session bound). The survey,
selection and run notes are private discovery records.

**Changes the bound needed.**

- `MAX_VEHICLES` is 20 in `telemetry/fleet_runtime.py`; `live_prepare` uses
  that constant instead of its own copy.
- The fleet dashboard derives its budgets from the bound: 4,096 / 20 = 204
  receipt-time buckets per vehicle for altitude and battery, and a track
  evenly thinned to at most 204 one-second points per vehicle (first point
  kept). The previous track query cut the last vehicles at `LIMIT 4096`.
  Both are checked in the pinned ClickHouse image at 20 vehicles. The
  *Vehicles* table is tall enough for 20 rows.

**Run `fleet20-20261214-01`.** Start to ready 119 s; each `add` 4--7 s; all
20 players *running* with no MAVLink loss. Then, while 9 long flights still
played: two vehicles paused and later resumed, one removed; the TaskManager
killed with SIGKILL and started again 133 s later; the serving worker
stopped and the archive worker killed for 30 s and started again.

| Observed | Value |
| --- | --- |
| Deliveries captured, published, archived, served | 29,090 each; lost 0, sequence gaps 0 |
| SQL rows / logical facts after recovery | 20,687 / 20,082 (repeats from the restore only) |
| `verify` | passed all eight checks; 20 of 20 ledgers equal to the archive |
| Peak memory, whole profile / 20 players | 4,027 MiB / 699 MiB (one player at most 56 MiB) |
| Peak memory by service | TaskManager 865, Kafka 677, ClickHouse 583, Grafana 506, JobManager 401, SeaweedFS 298 MiB |
| CPU, sum of containers | median 2.8 cores, peak 4.0 cores |
| Latest checkpointed fleet head | 48 KB (bound 331,776 bytes) |

A second run, `fleet20-20261214-02`, played the same 20 files without
faults; `verify` passed with 20,323 positions on 20 equal ledgers. Its
`complete` failed with `docker_kill` because the gateway had already ended
at its 30-minute lifetime; evidence collection therefore reports *partial*.

**Defects found and fixed.**

1. *A fleet head above 16 KB could not be restored.* `live_operator` chose
   the state limit from `self.runtime`, which is still unset while a
   restored head is checked, so the single-vehicle limit (16,384 bytes)
   applied. Four vehicles stayed below it; twenty produce 48 KB, and every
   restore failed with `live_operator_refused`. The limit now follows the
   runtime the session declares. Evidence: the job restored checkpoint 31
   with the fix and caught up to all 29,090 deliveries. An offline replay of
   the run's input through `FleetRuntime`, restoring the head after every
   100 events, processed all deliveries without an error.
2. *`quality.time_order` counted false violations in every fleet.* It
   compared native time along input offsets across all vehicles, whose boot
   clocks are unrelated; this run showed 2,674. Live runs now compare only
   consecutive rows of one vehicle (`system_id`); a single SITL run is
   unaffected. A test plants interleaved clocks and one real decrease.
3. *`ops resume` refused a fleet* by requiring the SITL container and its
   address. A fleet now skips both, and keeps a gateway that still runs.
4. *The Fleet table lost the player state of vehicles 17 to 20.* The serving
   worker read at most 16 player status files; it now reads `MAX_VEHICLES`.
   A test lists a full fleet.

**Recovery observations.**

- The job's restart strategy (3 attempts, 3 s apart) was exhausted 14 s
  after the kill, before the TaskManager was started again; the job failed,
  as configured. `docker kill` counts as a manual stop, so Docker's restart
  policy does not start the container again. Earlier drills started it at
  once.
- The first resubmission restored checkpoint 32 and failed on defect 1. The
  job script refuses a second resubmission from the same checkpoint (its job
  file already exists), and `ops resume` always takes the newest one, so the
  run was resubmitted from checkpoint 31 by hand. The older checkpoint
  re-emitted 605 facts; SQL shows them as physical repeats only.
- After the restore `ops resume` reported `not_ready`: every player had
  ended, so input could not advance as its readiness requires. Processing,
  archive and serving were caught up.

**Live lag at 20 vehicles: two causes, both fixed.** Twenty players publish
about 130 deliveries per second (about 88 facts per second). In runs 01 and
03 SQL fell behind by up to 45--80 s while all 20 played, so the *Vehicles*
table hid every value behind its 3 s freshness limit; it caught up after the
shorter flights ended, and verification passed. Runs 04--06 sampled every
5 s the input and output topic ends, the serving cursor, Flink's busy and
backpressure time per operator, and timers inside the serving loop:

1. *Serving wrote one evidence file per admitted output with its own
   fsync.* Under the run's write load each took about 16 ms, so serving
   admitted about 50 facts per second (3 s of every 5 s in that call) while
   the worker used under 40 % of its CPU. The admitted outputs of one batch
   (at most 64) are now written as one file, made durable before the batch's
   SQL rows and its cursor, as before. A serving worker restarted with the
   change caught up a 4,300-fact backlog at up to 400 facts per second with
   19 players running.
2. *The Flink job ran Python bundles of one element.* The live operator was
   then 100 % busy at about 130 events per second, with source backpressure,
   so any extra load made it fall behind. In plain Python the same per-event
   path (decode, accept, serialize the 46 KB fleet head) runs at about 1,800
   events per second; the rest was the per-bundle state flush to the JVM. The
   recording job now uses bundles of 128 elements or 50 ms, as the continuous
   job already does. Bundles finish before every checkpoint barrier, so state
   and output are unchanged; latency grows by at most 50 ms.

Run `fleet20-20261214-07` played the same 20 files with both changes from
the start: operator busy time at most 355 ms/s, serving at most 34 outputs
behind the output topic, the oldest position among observed vehicles 0.8 s
at the median of 129 samples (p95 1.6 s, one sample 7.2 s during the adds),
and every observed vehicle showed its values in 128 of 129 samples.
`verify` passed with 20 of 20 ledgers equal (20,323 positions). The bound of
20 is now also met by live freshness on this machine; the operator still
serializes the whole fleet head on every event, so the cost per event grows
with the number of vehicles.

The F09 job runs the same `recording_job` and serving worker, so both
changes were rerun on F09 on 2026-12-15. A TaskManager kill after 400 of
1,019 deliveries (`f09-bundle128-tm-20261215-01`, ADR-0053 drill) passed:
the latest completed checkpoint was restored, re-emission started at its
position, SQL and the archive rebuild equal the reference, and recovery took
29.2 s (earlier TaskManager drills: 14.4 to 37.2 s). The complete flight
(`f09-bundle128-full-20261215-01`, 39,760 deliveries) completed and
`verify` passed: 21,054 facts equal the reference in SQL and in the archive
rebuild, with no physical or logical repeats. Peak serving worker memory was
445 of 512 MiB (442 on 2026-11-17).

Not checked: a gateway restart within a fleet; a player restart; more than
one TaskManager loss; the AWS environment (ADR-0062) with 20 vehicles; a
serving crash between a batch's evidence file and its SQL write, after which
the batch may be written again under different offsets in its file name.
