"""A run's state never enters another run's job on Managed Flink."""

from collections.abc import Mapping

import pytest

from runtime.recording import managed_flink

APP = "fleet-telemetry-recording"
URI = "s3://data/runs/run-1/job.json"


class Fake:
    def __init__(self, run_uri: str | None) -> None:
        self.groups: list[dict[str, object]] = [
            {
                "PropertyGroupId": "kinesis.analytics.flink.run.options",
                "PropertyMap": {"python": "runtime/pyflink/managed_recording_job.py"},
            },
            {
                "PropertyGroupId": "FleetKafka",
                "PropertyMap": {"bootstrap.servers": "b"},
            },
        ]
        if run_uri is not None:
            self.groups.append(
                {"PropertyGroupId": "FleetRun", "PropertyMap": {"config_uri": run_uri}}
            )
        self.calls: list[tuple[str, dict[str, object]]] = []

    def describe_application(self, **kwargs: object) -> Mapping[str, object]:
        return {
            "ApplicationDetail": {
                "ApplicationStatus": "READY",
                "ApplicationVersionId": 7,
                "ApplicationConfigurationDescription": {
                    "EnvironmentPropertyDescriptions": {
                        "PropertyGroupDescriptions": self.groups
                    }
                },
            }
        }

    def update_application(self, **kwargs: object) -> Mapping[str, object]:
        self.calls.append(("update", kwargs))
        return {}

    def start_application(self, **kwargs: object) -> Mapping[str, object]:
        self.calls.append(("start", kwargs))
        return {}

    def stop_application(self, **kwargs: object) -> Mapping[str, object]:
        self.calls.append(("stop", kwargs))
        return {}


def test_new_run_skips_snapshots_and_keeps_terraform_groups() -> None:
    fake = Fake("s3://data/runs/run-0/job.json")
    managed_flink.start(fake, APP, URI)
    (_, update), (_, start) = fake.calls
    assert update["CurrentApplicationVersionId"] == 7
    groups = update["ApplicationConfigurationUpdate"]["EnvironmentPropertyUpdates"][  # type: ignore[index]
        "PropertyGroups"
    ]
    assert [g["PropertyGroupId"] for g in groups] == [
        "kinesis.analytics.flink.run.options",
        "FleetKafka",
        "FleetRun",
    ]
    assert groups[-1]["PropertyMap"] == {"config_uri": URI}
    restore = start["RunConfiguration"]["ApplicationRestoreConfiguration"]  # type: ignore[index]
    assert restore == {"ApplicationRestoreType": "SKIP_RESTORE_FROM_SNAPSHOT"}


def test_resume_restores_only_the_same_run() -> None:
    with pytest.raises(ValueError, match="managed_run_mismatch"):
        managed_flink.resume(Fake("s3://data/runs/run-0/job.json"), APP, URI)
    fake = Fake(URI)
    managed_flink.resume(fake, APP, URI)
    ((action, start),) = fake.calls
    restore = start["RunConfiguration"]["ApplicationRestoreConfiguration"]  # type: ignore[index]
    assert (action, restore) == (
        "start",
        {"ApplicationRestoreType": "RESTORE_FROM_LATEST_SNAPSHOT"},
    )
