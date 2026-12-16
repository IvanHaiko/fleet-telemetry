"""Operate the cloud version's recording job on Managed Service for Apache Flink.

The local tooling submits a job to its own JobManager. In the cloud version
(ADR-0062) the application exists from `terraform apply`; one run is started
by writing its job configuration to `runs/<run>/job.json` in the data bucket,
naming it in the application's `FleetRun` property group and starting the
application. The service owns checkpoints and snapshots:

- a new run starts without restoring, so no state of an earlier run can enter;
- `resume` restores the latest snapshot only while `FleetRun` still names
  the same run, so a snapshot is never applied to another run's job;
- `stop` lets the service take a snapshot first.

Runs on the cloud host with the instance role; no keys are read or stored.
"""

from __future__ import annotations

import importlib
import json
import re
from collections.abc import Mapping
from typing import Protocol, cast

from runtime.s3.boto_transport import (
    _pinned_sdk,
    _refuse_ambient_aws,
    instance_role_provider,
    make_role_client,
)
from telemetry.conversion_contract import json_line

Document = dict[str, object]
RUN_GROUP = "FleetRun"
_RUN = re.compile(r"[A-Za-z0-9_.-]{1,128}")
# Service states that mean the job is, or is about to be, processing.
ACTIVE = frozenset({"STARTING", "RUNNING", "UPDATING", "AUTOSCALING"})


class FlinkClient(Protocol):
    def describe_application(self, **kwargs: object) -> Mapping[str, object]: ...

    def update_application(self, **kwargs: object) -> Mapping[str, object]: ...

    def start_application(self, **kwargs: object) -> Mapping[str, object]: ...

    def stop_application(self, **kwargs: object) -> Mapping[str, object]: ...


class _CoreSession(Protocol):
    def register_component(self, name: str, component: object) -> None: ...


class _Resolver(Protocol):
    def CredentialResolver(self, providers: list[object]) -> object: ...


def config_uri(bucket: str, run_id: str) -> str:
    if _RUN.fullmatch(run_id) is None:
        raise ValueError("managed_run_id")
    return f"s3://{bucket}/runs/{run_id}/job.json"


def make_flink_client(region: str) -> FlinkClient:
    """The Managed Flink API with the instance role only, as for S3 and MSK."""
    return cast(FlinkClient, role_client("kinesisanalyticsv2", region))


def role_client(service: str, region: str) -> object:
    """A pinned AWS API client whose only credential source is the instance role.

    The cloud panel reads the Managed Flink application and its CloudWatch
    metrics with the same rule.
    """
    _refuse_ambient_aws()
    boto = _pinned_sdk()
    session = cast(
        _CoreSession, importlib.import_module("botocore.session").get_session()
    )
    session.register_component(
        "credential_provider",
        cast(
            _Resolver, importlib.import_module("botocore.credentials")
        ).CredentialResolver([instance_role_provider()]),
    )
    return boto.Session(botocore_session=session, region_name=region).client(
        service, region_name=region
    )


def _detail(client: FlinkClient, application: str) -> Mapping[str, object]:
    response = client.describe_application(ApplicationName=application)
    return cast(Mapping[str, object], response["ApplicationDetail"])


def _groups(detail: Mapping[str, object]) -> list[Document]:
    configuration = cast(
        Mapping[str, object], detail.get("ApplicationConfigurationDescription", {})
    )
    environment = cast(
        Mapping[str, object],
        configuration.get("EnvironmentPropertyDescriptions", {}),
    )
    return [
        {"PropertyGroupId": g["PropertyGroupId"], "PropertyMap": dict(g["PropertyMap"])}
        for g in cast(
            list[Mapping[str, Mapping[str, str]]],
            environment.get("PropertyGroupDescriptions", []),
        )
    ]


def current_run(client: FlinkClient, application: str) -> str | None:
    """The configuration URI that the application's `FleetRun` group names."""
    for group in _groups(_detail(client, application)):
        if group["PropertyGroupId"] == RUN_GROUP:
            return cast(dict[str, str], group["PropertyMap"]).get("config_uri")
    return None


def status(client: FlinkClient, application: str) -> Document:
    detail = _detail(client, application)
    return {
        "application_status": detail["ApplicationStatus"],
        "version": detail["ApplicationVersionId"],
        "config_uri": current_run(client, application),
    }


def upload_config(region: str, bucket: str, run_id: str, config: Document) -> str:
    """Write the run's job configuration once; an existing object is refused."""
    uri = config_uri(bucket, run_id)
    client = make_role_client(region=region, bucket=bucket)
    try:
        client.put_object(
            Bucket=bucket,
            Key=uri.removeprefix(f"s3://{bucket}/"),
            Body=json_line(config),
            IfNoneMatch="*",
        )
    finally:
        client.close()
    return uri


def start(client: FlinkClient, application: str, uri: str) -> Document:
    """Name the run in `FleetRun` and start it without restoring any snapshot."""
    detail = _detail(client, application)
    if detail["ApplicationStatus"] != "READY":
        raise ValueError("managed_application_not_ready")
    groups = [g for g in _groups(detail) if g["PropertyGroupId"] != RUN_GROUP]
    groups.append({"PropertyGroupId": RUN_GROUP, "PropertyMap": {"config_uri": uri}})
    client.update_application(
        ApplicationName=application,
        CurrentApplicationVersionId=detail["ApplicationVersionId"],
        ApplicationConfigurationUpdate={
            "EnvironmentPropertyUpdates": {"PropertyGroups": groups}
        },
    )
    client.start_application(
        ApplicationName=application,
        RunConfiguration={
            "ApplicationRestoreConfiguration": {
                "ApplicationRestoreType": "SKIP_RESTORE_FROM_SNAPSHOT"
            },
            "FlinkRunConfiguration": {"AllowNonRestoredState": False},
        },
    )
    return status(client, application)


def resume(client: FlinkClient, application: str, uri: str) -> Document:
    """Restart the same run from its latest snapshot; every state must map."""
    detail = _detail(client, application)
    if detail["ApplicationStatus"] != "READY":
        raise ValueError("managed_application_not_ready")
    if current_run(client, application) != uri:
        raise ValueError("managed_run_mismatch")
    client.start_application(
        ApplicationName=application,
        RunConfiguration={
            "ApplicationRestoreConfiguration": {
                "ApplicationRestoreType": "RESTORE_FROM_LATEST_SNAPSHOT"
            },
            "FlinkRunConfiguration": {"AllowNonRestoredState": False},
        },
    )
    return status(client, application)


def stop(client: FlinkClient, application: str) -> Document:
    """Stop gracefully; with snapshots enabled the service takes one first."""
    client.stop_application(ApplicationName=application, Force=False)
    return status(client, application)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["status", "start", "resume", "stop"])
    parser.add_argument("--region", default="eu-central-1")
    parser.add_argument("--application", required=True)
    parser.add_argument("--bucket", help="data bucket, for start and resume")
    parser.add_argument("--run-id")
    parser.add_argument("--config", help="job configuration to upload, for start")
    args = parser.parse_args()
    client = make_flink_client(args.region)
    if args.action == "status":
        result = status(client, args.application)
    elif args.action == "stop":
        result = stop(client, args.application)
    elif args.action == "resume":
        result = resume(client, args.application, config_uri(args.bucket, args.run_id))
    else:
        with open(args.config, "rb") as handle:
            config = cast(Document, json.loads(handle.read(4_194_305)))
        if config.get("run_id") != args.run_id:
            raise ValueError("managed_run_id")
        uri = upload_config(args.region, args.bucket, args.run_id, config)
        result = start(client, args.application, uri)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
