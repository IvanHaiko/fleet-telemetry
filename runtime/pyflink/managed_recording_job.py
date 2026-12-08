"""Run the recording job on Managed Service for Apache Flink (ADR-0062).

The service starts this file from `recording-job.zip`. The run's job
configuration is a JSON object in the data bucket under `runs/`; the
application's `FleetRun` property group names it, and the operations tooling
sets that group before each start. The configuration must use the MSK
topology, and its brokers must be the cluster's that Terraform recorded in the
`FleetKafka` group, so a configuration written for another environment is
refused. The service owns checkpoints, snapshots and restarts; the graph,
names and UIDs come from `recording_job.build_pipeline`, as locally.
"""

import json
import re
import sys
from pathlib import Path
from typing import cast

# The package keeps repository paths: `telemetry/` and `ulog_integrity.py`
# are at its root, two levels above this file.
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from pyflink.datastream import StreamExecutionEnvironment  # noqa: E402
from pyflink.java_gateway import get_gateway  # noqa: E402
from telemetry.continuous_connection import (  # noqa: E402
    MskConnection,
    parse_connection,
)
from telemetry.recording_runtime import MAX_SNAPSHOT_BYTES  # noqa: E402

from recording_job import build_pipeline, load_config, pipeline_settings  # noqa: E402

APPLICATION_PROPERTIES = Path("/etc/flink/application_properties.json")
_CONFIG_URI = re.compile(
    r"s3://(?P<bucket>[a-z0-9][a-z0-9.-]{1,61}[a-z0-9])"
    r"/runs/[A-Za-z0-9_.-]{1,128}/job\.json"
)


def property_groups(path: Path) -> dict[str, dict[str, str]]:
    """Read the service's property groups: a list of id and string map pairs."""
    groups: dict[str, dict[str, str]] = {}
    for group in json.loads(path.read_text(encoding="utf-8")):
        properties = group["PropertyMap"]
        if not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in properties.items()
        ):
            raise ValueError("managed_job_properties")
        groups[group["PropertyGroupId"]] = cast(dict[str, str], properties)
    return groups


def read_object(uri: str) -> bytes:
    """Read one bounded object through Flink's file system (the service's S3).

    One byte past the limit is read so that an oversized configuration is
    refused rather than truncated.
    """
    jvm = get_gateway().jvm
    path = jvm.org.apache.flink.core.fs.Path(uri)
    stream = path.getFileSystem().open(path)
    try:
        return bytes(stream.readNBytes(MAX_SNAPSHOT_BYTES + 1))
    finally:
        stream.close()


def main() -> None:
    groups = property_groups(APPLICATION_PROPERTIES)
    uri = groups["FleetRun"]["config_uri"]
    if _CONFIG_URI.fullmatch(uri) is None:
        raise ValueError("managed_job_config_uri")
    config, live = load_config(read_object(uri))
    connection = parse_connection(config["kafka_connection"])
    if not isinstance(connection, MskConnection):
        raise ValueError("managed_job_topology")
    cluster = groups["FleetKafka"]["bootstrap.servers"].split(",")
    if sorted(cluster) != sorted(connection.endpoints):
        raise ValueError("managed_job_cluster")
    env = StreamExecutionEnvironment.get_execution_environment(pipeline_settings())
    # UDF workers get their modules from the `pyFiles` run option, which
    # Terraform sets; the service refuses `add_python_file` from the program.
    build_pipeline(env, config, live)
    env.execute("bounded-recording-" + cast(str, config["run_id"]))


if __name__ == "__main__":
    main()
