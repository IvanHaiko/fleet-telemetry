# Fleet Telemetry

[![CI](https://github.com/IvanHaiko/fleet-telemetry/actions/workflows/m1.yml/badge.svg)](https://github.com/IvanHaiko/fleet-telemetry/actions/workflows/m1.yml)

A streaming data platform for drone flight telemetry. It takes PX4 flight logs
and live MAVLink streams through **Kafka → Flink → S3 archive → ClickHouse →
Grafana**, and keeps every value on a dashboard traceable to the original
recording.

Every event carries its measurement ID, units, source clock and delivery
history. That makes it possible to explain any value, to tell a missing
reading from a zero, and to prove that a retry or a restart did not change the
answer. The platform only observes telemetry; it never controls a vehicle.

![Fleet operator panel showing a running F09 replay, service health and stream counters](docs/assets/fleet-operator-panel.png)

*During replay of the public F09 flight, Overview shows how many messages the
gateway has published, how many inputs reached the archive and how many
positions are already visible in ClickHouse.*

## How it works

```mermaid
flowchart LR
    Source[PX4 flight log / live MAVLink / synthetic fixture] --> Adapter[Adapter or gateway]
    Adapter --> Input[Kafka input]
    Input --> Flink[Flink: validation, association, windows]
    Input --> Archive[Archive worker]
    Archive --> S3[(S3 archive)]
    Flink --> Output[Kafka results]
    Output --> Serve[Serving worker]
    S3 -. archive complete? .-> Serve
    Serve --> CH[(ClickHouse)]
    CH --> Grafana[Grafana dashboards]
```

- **Originals are kept.** The raw recording or capture and the exact Kafka
  records are archived independently of Flink, so any result can be rebuilt
  from the archive alone and compared.
- **Missing is not zero.** Unknown, stale and rejected values are explicit
  states with reasons, not defaults.
- **Two clocks.** Measurement time and delivery time are separate fields; a
  replay never pretends to be live.
- **Serving waits for the archive.** ClickHouse only receives facts whose
  inputs are already archived.
- **At-least-once, deduplicated at the edge.** Kafka output may repeat; the
  serving layer reconciles content and deduplicates by logical ID.

Component boundaries and delivery semantics are in
[architecture](docs/architecture.md); identity, units and time rules in
[data contracts](docs/data-contracts.md); each significant choice in an
[architecture decision record](docs/adr/).

## What it does today

- **Replays a real flight end to end.** The complete 39-minute PX4 flight
  F09 becomes 21,054 facts in ClickHouse whose content equals a reference
  computed from the file. Three further PX4 logs replayed the same way.
- **Takes a live MAVLink source.** A simulated PX4 (SITL) goes through a
  gateway with durable raw capture into the same path; the dashboard shows
  *observed*, *stale* and *unknown* as the link changes.
- **Survives faults and restarts.** A killed Flink TaskManager, a serving
  crash between write and cursor, a paused archive and a whole-profile stop
  all recover without loss or logical repeats.
- **Explains itself.** `ops status` and a *Run health* panel give every
  signal a threshold and a state, and say which stage stopped when a value
  stops changing.
- **Inspects any PX4 log offline.** One command lists a file's topics, fields
  and samples and says which views it supports, without services.
- **Scales on synthetic load.** 100 vehicles at 5 Hz on two computers:
  360,100 events reconciled across Kafka, archive and SQL
  ([report](docs/case-studies/m6-load-500-8g.md)).
- **Plays recorded flights as a fleet.** Each ULog file becomes a virtual PX4
  that sends MAVLink to the same gateway a physical vehicle would use; vehicles
  join, pause and end independently while the session runs, and each shows
  only what its file contains. Twenty flights played at once on one machine:
  none of 29,090 deliveries lost, every vehicle's ledger equal to the archive,
  and the dashboard's positions 0.8 s old at the median. [Fleet of 20](docs/adr/0060-recorded-flights-as-virtual-vehicles.md#twenty-vehicle-run-2026-12-14)
- **Runs on AWS as well.** The same code runs on Amazon MSK, Managed Flink
  and S3, with ClickHouse and Grafana on one EC2 host; Terraform creates the
  environment for a demo and destroys it afterwards. The complete F09 flight,
  with a Flink snapshot restart halfway through, produced the same 21,054
  facts by content hash as the local reference. A fleet of 20 recorded
  flights then ran there with no lost packets and SQL equal to the archive
  rebuild. A read-only version of the operator panel runs on the cloud host
  and shows MSK, Managed Flink, S3, ClickHouse and Grafana health with the
  live counters. [Cloud version](docs/adr/0062-local-and-cloud-versions.md#fleet-of-20-flights-2026-12-15), [cloud panel](docs/adr/0062-local-and-cloud-versions.md#cloud-panel-and-demo-recording-2026-12-16)

The [roadmap](docs/roadmap.md) has the current state and the order of work;
next is a historical analytical layer in Databricks, built from the S3
archive.

## Run it

### Start a fleet replay on Windows

**First-time setup.** From the repository root, run `uv sync --locked --python 3.13 --extra ulog`
with uv 0.11.19 to create the `.venv` used by the launcher. The full fleet
profile also needs Docker Desktop with 12 GiB and 8 CPUs, the local runtime
images, the prepared Linux worker packages and the Grafana ClickHouse plugin.
Bring a local PX4 `.ulg` recording. See the [image prerequisites](docs/guides/f09-single-machine-run.md#prerequisites)
and [live-profile dependencies](docs/guides/live-sitl-recording-run.md#what-it-needs).

1. Start Docker Desktop. In File Explorer, double-click **Fleet Panel.cmd**
   at the repository root and leave its console window open. The browser opens
   the [local operator panel](http://127.0.0.1:18765/).
2. Click **Start session** and wait for **Running**. Under **Recording library**,
   select **Add to session** beside a recording. Use **Choose ULog** for another
   local file. Each added recording appears as a virtual vehicle.
3. On **Overview**, check the vehicles, service health and running Flink jobs.
   Open **Grafana** to see their tracks and telemetry. The panel signs you in
   automatically as a viewer.
4. To finish, click **Complete**, wait for completion, then **Verify** and
   **Stop**. To revisit a saved dashboard, open **Run history** and click
   **Load view**. Use **Close historical view** before starting another fleet.

For per-vehicle controls, early stops and troubleshooting, see the
[fleet operator runbook](docs/guides/operations-runbook.md#fleet-operator-panel).

### Kafka and Flink on one machine

You need Docker with Compose (at least 6 GiB of memory and 4 CPUs) and Python
3.13. The helper uses only the standard library.

```sh
python scripts/local.py start   # one Kafka broker, Flink JobManager + TaskManager
python scripts/local.py demo    # convert a fixture, run the Flink SQL job, read back
python scripts/local.py stop    # keeps Kafka and checkpoint volumes
```

Success prints `"status": "verified", "measurements": 3`. The
[local guide](docs/local-development.md) covers ports, resources and limits.

### Single-recording replay from the command line

The full profile (Kafka, Flink, archive, ClickHouse, Grafana) needs Docker
with 12 GiB and 8 CPUs. Use the same run ID for each command:

```powershell
.venv/Scripts/python.exe -m telemetry.ulog_inventory <file.ulg>
.venv/Scripts/python.exe -m runtime.recording.ops start --run-id <run> --source-file <file.ulg> --rights "<licence>" --reference "<origin>"
.venv/Scripts/python.exe -m runtime.recording.ops status --run-id <run>
.venv/Scripts/python.exe -m runtime.recording.ops complete --run-id <run> --timeout 3600
.venv/Scripts/python.exe -m runtime.recording.ops verify --run-id <run>
.venv/Scripts/python.exe -m runtime.recording.ops stop --run-id <run>
```

The [operator runbook](docs/guides/operations-runbook.md) has the
prerequisites, the live source and what each status means. Flight recordings
are not part of the repository.

### Without Docker

The [conversion guide](docs/guides/bounded-conversion.md) turns the checked-in
synthetic fixture into canonical events and verifies the run with Python and
[uv](https://docs.astral.sh/uv/) only.

## Screenshots

![Fleet panel Grafana tab showing F09's connection state, map position, altitude and battery](docs/assets/fleet-panel-grafana.png)

*The Grafana tab during the same replay. The vehicle table identifies the
source as a recording and shows the age of its latest receipt in seconds.*

<details>
<summary>Live view and system monitoring</summary>

![Live battery telemetry with fresh, stale and missing readings](docs/assets/synthetic-telemetry.png)

*Stale and missing readings stay visible instead of looking like healthy
current values. Synthetic data.*

![Grafana system monitoring: targets, Flink jobs, JVM resources and alerts](docs/assets/system-monitoring.png)

*System monitoring from a local run.*

</details>

## Status

A working local research prototype, not a production system. Not covered:
physical vehicles and radio links, broker and host failures, and unattended
alerting. The cloud version has run one complete flight and a fleet of 20
flights; with all 20 playing, positions there lagged by 30 to 55 s, and
recovery from a failure is not yet verified.

## Development

```sh
uv run --no-sync python scripts/check-m1.py --profile synthetic
```

The check runner verifies the lockfile and runs Ruff, strict mypy, the test
suite and a fresh conversion. The [contributor guide](CONTRIBUTING.md) covers
focused checks and the Flink and broker test suites.

| Path | Contents |
| --- | --- |
| `telemetry/` | Event contracts, validation, processing, archive and serving logic |
| `runtime/` | Kafka, Flink, S3, ClickHouse and Grafana configuration and workers |
| `compose.yaml`, `compose/` | The one-machine starter and the additional profiles |
| `scripts/` | Scenario runners and operational checks |
| `tests/` | Unit and regression tests with small synthetic fixtures |
| `docs/` | Architecture, contracts, guides, case studies and ADRs ([index](docs/README.md)) |
| `contributions/` | An upstream fix for a Windows Kafka client bug ([details](contributions/confluent-kafka-uuid-int64/README.md)) |

## License and data

Code and documentation are released under the [MIT License](LICENSE).
Third-party material keeps its own license. Flight recordings are not included
in this repository; screenshots contain flight data from a public CC BY 4.0
research log, synthetic telemetry and local service metrics only.
