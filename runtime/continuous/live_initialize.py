"""Initialize one fresh live PX4 SITL scope on the recording profile (ADR-0054).

Runs once inside the worker container after Kafka, SeaweedFS and ClickHouse
are up. Topics, database, users, bucket and evidence must all be new; an
existing scope refuses. Generated run passwords stay in the evidence volume's
role configs. Rollback stops the profile and retains every volume.

With `--msk-bootstrap` it initializes the cloud version instead (ADR-0062), as
`recording_initialize` does for F09: topics on MSK, the archive under the run's
prefix in the platform's bucket through the instance role, and a job
configuration without local checkpoint paths for Managed Flink.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from runtime.clickhouse.transport import HttpConfig
from runtime.continuous.kafka import Kafka
from runtime.continuous.live_sql import FleetSQL, LiveSQL
from runtime.continuous.recording_initialize import (
    CLUSTER_ID,
    CONNECTION,
    S3_ENDPOINT,
    SQL_PORT,
    Cloud,
    cluster_id,
    create_bucket,
    create_sql,
    create_topics,
    private_json,
    require,
)
from telemetry.conversion_contract import (
    integer_value,
    json_line,
    json_object,
    object_value,
    string_value,
)
from telemetry.fleet_runtime import (
    FLEET_PROFILE,
    fleet_config,
)
from telemetry.live_runtime import (
    SESSION_PROFILE,
    Document,
    session_config,
)
from telemetry.local_io import read_bounded


def initialize(private: Path, evidence: Path, cloud: Cloud | None = None) -> Document:
    secrets = json_object(read_bounded(private / "secrets.json", 65536))
    plan = json_object(read_bounded(private / "live-run.json", 65536))
    require(plan.get("format_version") == "px4-live-run-v1", "live_run_plan")
    run = string_value(plan["run_id"])
    root = evidence / run
    require(evidence.is_dir() and not root.exists(), "live_evidence_exists")
    # A fleet session admits vehicles as players declare them (ADR-0060);
    # otherwise one declared SITL source (ADR-0054).
    fleet = "fleet" in plan
    session = (
        fleet_config(
            {
                "profile": FLEET_PROFILE,
                "run_id": run,
                "max_receipt_age_ms": plan["max_receipt_age_ms"],
                "max_vehicles": object_value(plan["fleet"])["max_vehicles"],
            }
        )
        if fleet
        else session_config(
            {
                "profile": SESSION_PROFILE,
                "run_id": run,
                "source": object_value(plan["source"]),
                "max_receipt_age_ms": plan["max_receipt_age_ms"],
            }
        )
    )
    session_sha256 = hashlib.sha256(json_line(session)).hexdigest()
    limit = integer_value(plan["max_deliveries"])

    if cloud is None:
        connection, bootstrap = CONNECTION, string_value(CONNECTION["endpoint"])
        kafka = Kafka(bootstrap, CLUSTER_ID, connection)
    else:
        connection, bootstrap = cloud.connection(), cloud.bootstrap
        kafka = Kafka(bootstrap, cluster_id(bootstrap, connection), connection)
    sources = create_topics(kafka, run)
    database = string_value(plan["database"])
    roles = create_sql(
        HttpConfig(
            SQL_PORT, database, "bootstrap", string_value(secrets["ch_bootstrap"]), 15
        ),
        database,
        string_value(secrets["grafana_reader"]),
        FleetSQL if fleet else LiveSQL,
        ("facts", "progress", "collector", "vehicles")
        if fleet
        else ("facts", "progress", "collector"),
    )
    storage: Document
    job_state: Document
    if cloud is None:
        keys = object_value(secrets["s3"])
        bucket = string_value(plan["bucket"])
        create_bucket(bucket, object_value(keys["bootstrap"]))
        storage = {
            "endpoint": S3_ENDPOINT,
            "bucket": bucket,
            "prefix": f"archive-v1/{run}/",
            "writer": keys["writer"],
            "reader": keys["reader"],
        }
        job_state = {
            "checkpoint_directory": f"file:///state/{run}-checkpoints",
            "job_file": f"/state/{run}-job.json",
        }
    else:
        # The platform's archive bucket exists and refuses deletes; the run's
        # prefix is fresh because the archive store refuses overwrites.
        bucket = cloud.bucket
        storage = {
            "credentials": "instance-role",
            "region": cloud.region,
            "bucket": bucket,
            "prefix": f"archive-v1/{run}/",
        }
        # Managed Flink owns checkpoints and snapshots; there is no job file.
        job_state = {}
    common: Document = {
        "format_version": "px4-live-runtime-v1",
        "run_id": run,
        "bootstrap": bootstrap,
        "kafka_connection": connection,
        "sources": sources,
        "session": session,
        "session_sha256": session_sha256,
        "max_deliveries": limit,
        "archive_plan": {
            "format_version": "continuous-archive-plan-v1",
            "partitions": 1,
            "source": sources["input"],
            "run_id": run,
            "session_sha256": session_sha256,
            "max_deliveries": limit,
        },
        "duration_seconds": integer_value(plan["duration_seconds"]) + 600,
        "evidence": str(root / "state"),
    }
    configs: dict[str, Document] = {
        "gateway": {
            **common,
            "duration_seconds": plan["duration_seconds"],
            "udp_port": plan["udp_port"],
        },
        "archive": {**common, "storage": storage},
        "serve": {
            **common,
            "storage": {k: v for k, v in storage.items() if k != "writer"},
            "sql_admin": roles["writer"],
            "sql_reader": roles["reader"],
        },
        # The job carries no S3 or SQL credentials.
        "job": {
            "format_version": "px4-live-job-v1",
            "run_id": run,
            "input_topic": object_value(sources["input"])["topic"],
            "output_topic": object_value(sources["output"])["topic"],
            "processing_group": run + "-processing",
            "source": sources["input"],
            "session": session,
            "session_sha256": session_sha256,
            "max_deliveries": limit,
            "kafka_connection": connection,
            "bootstrap": bootstrap,
            **job_state,
        },
    }
    previous = os.umask(0o077)
    try:
        root.mkdir(mode=0o700)
        (root / "config").mkdir(mode=0o700)
        (root / "state").mkdir(mode=0o700)
        for role, document in configs.items():
            private_json(root / "config" / f"{role}.json", document)
    finally:
        os.umask(previous)
    summary: Document = {
        "run_id": run,
        "sources": sources,
        "database": database,
        "bucket": bucket,
        "session_sha256": session_sha256,
        "max_deliveries": limit,
    }
    private_json(root / "initialized.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--msk-bootstrap", help="cloud version: MSK IAM endpoints")
    parser.add_argument("--region", help="cloud version: AWS region")
    parser.add_argument("--archive-bucket", help="cloud version: archive bucket")
    args = parser.parse_args(argv)
    cloud_args = (args.msk_bootstrap, args.region, args.archive_bucket)
    if any(cloud_args) and not all(cloud_args):
        parser.error("--msk-bootstrap, --region and --archive-bucket go together")
    try:
        summary = initialize(
            args.private,
            args.evidence,
            Cloud(*cloud_args) if all(cloud_args) else None,
        )
    except Exception as error:
        # Trust boundary: client exceptions may embed credentials or paths.
        print(json.dumps({"status": "failed", "category": type(error).__name__}))
        return 2
    print(json.dumps({"status": "initialized", **summary}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
