"""Read-only operator console for a fleet session on the cloud host (ADR-0062).

The local panel (`runtime.recording.panel`) drives Docker on the operator's
machine. In the cloud version the session runs on the one EC2 host, Kafka is
MSK and Flink is the Managed Flink application, so this console runs there as
a container from the release image and only observes:

- MSK: the cluster identity, broker count and input topic partitions through
  the same IAM Kafka client as the workers;
- Managed Flink: the application status and run through
  `runtime.recording.managed_flink`, and its uptime, last checkpoint duration
  and full restarts from CloudWatch;
- S3: the run's archive prefix and the archive worker's archived inputs;
- ClickHouse: facts and the live state, as the Grafana reader;
- Grafana: its health, and a Viewer session for the embedded dashboard.

It shares Grafana's network namespace, so the viewer sign-in is a loopback
request inside Grafana as locally, and publishes the same page on the host's
loopback, reached through a Session Manager port forward. It starts and stops
nothing: the session is operated with the host's fleet commands. Output holds
counts, states and ages only, never values, coordinates or credentials.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import math
import os
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as ProbeTimeout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import urlencode

from runtime.continuous.kafka import Kafka
from runtime.recording import managed_flink
from runtime.recording.fleet import vehicle_rows
from runtime.recording.panel import Handler, LocalServer
from runtime.recording.panel_services import VIEWER, check_viewer, session_cookie
from runtime.recording.profile import Document

LABELS = {
    "kafka": "Amazon MSK",
    "jobmanager": "Managed Flink",
    "archive": "Amazon S3",
    "serving": "ClickHouse",
    "grafana": "Grafana",
}
SQL_HOST = "storage"  # ClickHouse's alias on the Compose network, as for Grafana
GRAFANA = ("127.0.0.1", 3000)
STREAM_S = 3.0
HEALTH_EVERY = 4  # AWS probes every fourth stream sample, about 12 s
PROBE_S = 8.0


class _Lister(Protocol):
    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]: ...


class _Metrics(Protocol):
    def get_metric_data(self, **kwargs: object) -> Mapping[str, object]: ...


def read_json(path: Path) -> Document | None:
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None  # missing, or replaced mid-read: read again next sample
    return cast(Document, value) if isinstance(value, dict) else None


def finite(value: object) -> float | None:
    if isinstance(value, int | float) and math.isfinite(value):
        return float(value)
    return None


def minutes(ms: float) -> str:
    total = int(ms // 60_000)
    return f"{total // 60} h {total % 60} min" if total >= 60 else f"{total} min"


def flink_detail(status: Document, metrics: Mapping[str, float | None]) -> Document:
    """The Managed Flink row from the application status and CloudWatch."""
    state = str(status.get("application_status"))
    parts = [state.capitalize()]
    if metrics.get("uptime") is not None:
        parts.append("up " + minutes(cast(float, metrics["uptime"])))
    if metrics.get("lastCheckpointDuration") is not None:
        seconds = cast(float, metrics["lastCheckpointDuration"]) / 1000
        parts.append(f"checkpoint {seconds:.1f} s")
    restarts = metrics.get("fullRestarts")
    if restarts is not None:
        parts.append(f"{int(restarts)} restarts")
    return {
        "state": "Live"
        if state == "RUNNING"
        else ("Starting" if state in managed_flink.ACTIVE else "Unhealthy"),
        "detail": " · ".join(parts),
    }


def stream_row(
    gateway: Document | None,
    archive: Document | None,
    sql: Document | None,
    error: str | None,
    now_ms: int,
) -> Document:
    """The three counters of the local stream monitor, from the cloud state."""
    return {
        "ack": (gateway or {}).get("published"),
        "archived": (archive or {}).get("input_next"),
        "visible": (sql or {}).get("visible"),
        "error": error,
        "t_ms": now_ms,
    }


class CloudConsole:
    """Samples outside the HTTP threads; `snapshot` only copies the last sample."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.run: str = args.run_id
        self.region: str = args.region
        self.application: str = args.application
        self.archive_bucket: str = args.archive_bucket
        self.state = Path(args.evidence) / self.run / "state"
        serve = read_json(Path(args.evidence) / self.run / "config" / "serve.json")
        if serve is None:
            raise ValueError("serve_config_missing")
        self.serve = serve
        reader = cast(Document, serve["sql_reader"])
        self.database = str(reader["database"])
        self.sql_user = args.sql_user
        self.sql_password = os.environ["RECORDING_GRAFANA_READER_PASSWORD"]
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=5)
        self.kafka: Kafka | None = None
        self.flink: object = None
        self.metrics: _Metrics | None = None
        self.s3: _Lister | None = None
        self.sample: Document = {
            "run": self.run,
            "phase": "Connecting",
            "health": {},
            "stream": stream_row(None, None, None, None, 0),
            "fleet": {"vehicles": []},
        }

    # -- ClickHouse, as the Grafana reader over the Compose network ------------
    def query(self, sql: str) -> list[Document]:
        connection = http.client.HTTPConnection(SQL_HOST, 8123, timeout=5)
        try:
            token = base64.b64encode(
                f"{self.sql_user}:{self.sql_password}".encode()
            ).decode()
            connection.request(
                "POST",
                "/?" + urlencode({"database": self.database, "readonly": "1"}),
                body=(sql + " FORMAT JSONEachRow").encode(),
                headers={"Authorization": "Basic " + token},
            )
            response = connection.getresponse()
            body = response.read(1 << 20)
            if response.status != 200:
                raise OSError(f"clickhouse_http_{response.status}")
        finally:
            connection.close()
        return [cast(Document, json.loads(line)) for line in body.splitlines()]

    def sql_sample(self) -> Document:
        row = self.query(
            "SELECT (SELECT uniqExact(input_offset) FROM facts) AS visible, "
            "(SELECT count() FROM facts) AS facts, "
            "countIf(connection = 'observed') AS observed, "
            "quantileIf(0.5)(position_age_ms, connection = 'observed') AS age_ms "
            "FROM fleet_state WHERE facts > 0"
        )[0]
        return {
            "visible": row.get("visible"),
            "facts": row.get("facts"),
            "observed": row.get("observed"),
            "age_ms": finite(row.get("age_ms")),
        }

    # -- AWS and Grafana probes ------------------------------------------------
    def probe_kafka(self) -> Document:
        source = cast(Document, cast(Document, self.serve["sources"])["input"])
        if self.kafka is None:
            self.kafka = Kafka(
                str(self.serve["bootstrap"]),
                str(source["cluster_id"]),
                self.serve["kafka_connection"],
            )
        kafka = self.kafka
        kafka.describe(str(source["topic"]))
        return {
            "state": "Live",
            "detail": f"{kafka.brokers} brokers · {kafka.partitions} partitions · IAM",
        }

    def cloudwatch(self) -> dict[str, float | None]:
        if self.metrics is None:
            self.metrics = cast(
                _Metrics, managed_flink.role_client("cloudwatch", self.region)
            )
        end = datetime.now(UTC)
        queries = [
            {
                "Id": f"m{i}",
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/KinesisAnalytics",
                        "MetricName": name,
                        "Dimensions": [
                            {"Name": "Application", "Value": self.application}
                        ],
                    },
                    "Period": 60,
                    "Stat": "Maximum",
                },
            }
            for i, name in enumerate(
                ("uptime", "lastCheckpointDuration", "fullRestarts")
            )
        ]
        answer = self.metrics.get_metric_data(
            MetricDataQueries=queries,
            StartTime=end - timedelta(minutes=10),
            EndTime=end,
            ScanBy="TimestampDescending",
        )
        names = ("uptime", "lastCheckpointDuration", "fullRestarts")
        found: dict[str, float | None] = dict.fromkeys(names)
        for result in cast(list[Document], answer.get("MetricDataResults", [])):
            values = cast(list[float], result.get("Values", []))
            index = int(str(result.get("Id", "m9"))[1:])
            if values and index < len(names):
                found[names[index]] = finite(values[0])
        return found

    def probe_flink(self) -> Document:
        if self.flink is None:
            self.flink = managed_flink.make_flink_client(self.region)
        status = managed_flink.status(
            cast(managed_flink.FlinkClient, self.flink), self.application
        )
        if not str(status.get("config_uri") or "").endswith(f"/{self.run}/job.json"):
            return {"state": "Unhealthy", "detail": "Application runs another run"}
        try:
            metrics = self.cloudwatch()
        except Exception:  # metrics are optional detail; the status stands
            metrics = {}
        return flink_detail(status, metrics)

    def probe_s3(self, archive: Document | None) -> Document:
        if self.s3 is None:
            from runtime.s3.boto_transport import make_role_client

            self.s3 = cast(
                _Lister,
                make_role_client(region=self.region, bucket=self.archive_bucket),
            )
        prefix = f"archive-v1/{self.run}/"
        listed = self.s3.list_objects_v2(
            Bucket=self.archive_bucket, Prefix=prefix, MaxKeys=1
        )
        archived = (archive or {}).get("input_next")
        if not listed.get("KeyCount"):
            return {"state": "Starting", "detail": "No archive objects yet"}
        count = f"{archived:,}" if isinstance(archived, int) else "—"
        return {"state": "Live", "detail": f"{count} inputs archived"}

    def grafana(self, method: str, path: str) -> tuple[int, str, str]:
        connection = http.client.HTTPConnection(*GRAFANA, timeout=4)
        try:
            connection.request(method, path, headers={"X-Fleet-Panel-Viewer": VIEWER})
            response = connection.getresponse()
            headers = "\n".join(f"{k}: {v}" for k, v in response.getheaders())
            return response.status, headers, response.read(1 << 16).decode()
        finally:
            connection.close()

    def probe_grafana(self) -> Document:
        connection = http.client.HTTPConnection(*GRAFANA, timeout=4)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            ok = (
                response.status == 200
                and json.loads(response.read(4096)).get("database") == "ok"
            )
        finally:
            connection.close()
        return {
            "state": "Live" if ok else "Unhealthy",
            "detail": "Database ok" if ok else "Health check failed",
        }

    def health(self, archive: Document | None, sql: Document | None) -> Document:
        probes: dict[str, Callable[[], Document]] = {
            "kafka": self.probe_kafka,
            "jobmanager": self.probe_flink,
            "archive": lambda: self.probe_s3(archive),
            "grafana": self.probe_grafana,
        }
        futures = {name: self.pool.submit(probe) for name, probe in probes.items()}
        rows: Document = {}
        for name, future in futures.items():
            try:
                rows[name] = future.result(PROBE_S)
            except ProbeTimeout:
                rows[name] = {"state": "Unknown", "detail": "Probe timed out"}
            except Exception as failure:  # shown as a state, never hidden
                rows[name] = {"state": "Unhealthy", "detail": type(failure).__name__}
        if sql is None:
            rows["serving"] = {"state": "Unhealthy", "detail": "Query failed"}
        else:
            age = finite(sql.get("age_ms"))
            fresh = "" if age is None else f" · position age {age / 1000:.1f} s"
            rows["serving"] = {
                "state": "Live",
                "detail": f"{sql.get('observed')} vehicles observed{fresh}",
            }
        return {"services": rows, "at": time.time()}

    # -- One sample ------------------------------------------------------------
    def step(self, with_health: bool) -> None:
        now_ms = time.time_ns() // 1_000_000
        gateway = read_json(self.state / "gateway-status.json")
        archive = read_json(self.state / "archive-status.json")
        sql: Document | None
        error = None
        try:
            sql = self.sql_sample()
        except Exception as failure:  # recorded, never shown as unchanged
            sql, error = None, type(failure).__name__
        players: dict[str, Document] = {}
        for vehicle in cast(Document, (gateway or {}).get("vehicles", {})):
            row = read_json(self.state / "players" / f"{vehicle}.status.json")
            if row is not None:
                players[vehicle] = row
        clock = int(cast(int, (gateway or {}).get("written_ms") or now_ms))
        rows = vehicle_rows(gateway or {}, clock, players)
        status = (gateway or {}).get("status")
        phase = {"running": "Running", "completed": "Completed"}.get(
            str(status), "Starting"
        )
        with self.lock:
            previous = cast(Document, self.sample["health"])
        health = self.health(archive, sql) if with_health else previous
        sample: Document = {
            "run": self.run,
            "phase": phase,
            "health": health,
            "stream": stream_row(gateway, archive, sql, error, now_ms),
            "fleet": {"gateway": status, "vehicles": rows},
        }
        with self.lock:
            self.sample = sample

    def loop(self) -> None:
        count = 0
        while True:
            began = time.monotonic()
            try:
                self.step(count % HEALTH_EVERY == 0)
            except Exception as failure:  # keep sampling; the page shows the age
                with self.lock:
                    stream = cast(Document, self.sample["stream"])
                    stream["error"] = type(failure).__name__
            count += 1
            time.sleep(max(0.0, STREAM_S - (time.monotonic() - began)))

    # -- The page's interface, shared with the local console ------------------
    def snapshot(self) -> Document:
        with self.lock:
            sample = dict(self.sample)
        return {
            **sample,
            "mode": "cloud",
            "site": f"AWS · {self.region}",
            "labels": LABELS,
            "event": None,
            "view": None,
            "task": None,
            "message": "Read-only: the session is operated on the host.",
            "history": [],
            "sources": [],
            "members": {},
        }

    def submit(self, action: str, key: str) -> None:
        raise ValueError("The cloud console is read-only.")

    def sign_in(self, run: object) -> str:
        with self.lock:
            phase = self.sample["phase"]
        if run != self.run or phase not in {"Running", "Completed"}:
            raise ValueError("Open a running session first.")
        try:
            user = self.grafana("GET", "/api/user")
            orgs = self.grafana("GET", "/api/user/orgs")
            if user[0] != 200 or orgs[0] != 200:
                raise ValueError("Viewer sign-in is unavailable.")
            check_viewer(user[2], orgs[2])
            return session_cookie(self.grafana("GET", "/login")[1])
        except (OSError, http.client.HTTPException) as error:
            raise ValueError("Grafana sign-in unavailable.") from error


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--application", required=True)
    parser.add_argument("--archive-bucket", required=True)
    parser.add_argument("--evidence", default="/evidence")
    parser.add_argument("--sql-user", default="recording_grafana")
    # Inside Grafana's namespace; Docker publishes it on the host's loopback.
    parser.add_argument("--bind", default="0.0.0.0")
    args = parser.parse_args()
    console = CloudConsole(args)
    threading.Thread(target=console.loop, daemon=True).start()
    # The page's interface: snapshot, submit and sign_in, as the local Console.
    Handler.console = console  # type: ignore[assignment]
    with LocalServer((args.bind, 18765), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
