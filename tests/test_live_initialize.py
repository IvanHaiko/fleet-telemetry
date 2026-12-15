"""The cloud fleet scope: MSK, the instance role and no local Flink state."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from runtime.continuous import live_initialize
from runtime.continuous.recording_initialize import Cloud
from telemetry.continuous_connection import MskConnection, bind_job_runtime

BROKERS = ",".join(
    f"b-{n}.fleettelemetry.ab12cd.c2.kafka.eu-central-1.amazonaws.com:9098"
    for n in (1, 2)
)


def test_cloud_fleet_scope_binds_msk_and_the_instance_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Managed Flink refuses a job that names a local checkpoint path, and the
    # host has no archive keys; both would fail only on a paid environment.
    run = "fleet-cloud-01"
    private, evidence = tmp_path / "private", tmp_path / "evidence"
    private.mkdir()
    evidence.mkdir()
    (private / "secrets.json").write_text(
        json.dumps({"ch_bootstrap": "x", "grafana_reader": "y"})
    )
    (private / "live-run.json").write_text(
        json.dumps(
            {
                "format_version": "px4-live-run-v1",
                "run_id": run,
                "database": "fleet_cloud_01",
                "bucket": "unused-locally",
                "fleet": {"max_vehicles": 20},
                "max_receipt_age_ms": 3000,
                "max_deliveries": 50_000,
                "duration_seconds": 1800,
                "udp_port": 14560,
            }
        )
    )
    sources = {
        which: {
            "cluster_id": "msk-cluster",
            "topic_id": "AAAAAAAAAAAAAAAAAAAAAA",
            "topic": f"telemetry.{run}.{which}.v1",
        }
        for which in ("input", "output")
    }
    monkeypatch.setattr(live_initialize, "Kafka", lambda *args: object())
    monkeypatch.setattr(live_initialize, "cluster_id", lambda *args: "msk-cluster")
    monkeypatch.setattr(live_initialize, "create_topics", lambda *args: sources)
    monkeypatch.setattr(
        live_initialize, "create_sql", lambda *args: {"writer": {}, "reader": {}}
    )

    cloud = Cloud(BROKERS, "eu-central-1", "archive-bucket")
    summary = live_initialize.initialize(private, evidence, cloud)

    config = evidence / run / "config"
    job = json.loads((config / "job.json").read_text())
    assert isinstance(bind_job_runtime(job, "live_job"), MskConnection)
    for role in ("archive", "serve"):
        storage = json.loads((config / f"{role}.json").read_text())["storage"]
        assert storage == {
            "credentials": "instance-role",
            "region": "eu-central-1",
            "bucket": "archive-bucket",
            "prefix": f"archive-v1/{run}/",
        }
    assert summary["bucket"] == "archive-bucket"
