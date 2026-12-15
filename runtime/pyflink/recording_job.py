"""Submit the recording Kafka -> managed association -> Kafka job.

The configuration's format selects the F09 recording lane or the live PX4 SITL
lane (ADR-0054); each has its own operator state names and UIDs. The graph is
built by `build_pipeline`, which `managed_recording_job.py` reuses on Managed
Service for Apache Flink (ADR-0062); `run` is the local submission.
"""

import argparse
import os
import re
from pathlib import Path
from typing import cast

from pyflink.common import Configuration, Types
from pyflink.common.serialization import SimpleStringSchema
from pyflink.datastream import (
    CheckpointingMode,
    ExternalizedCheckpointRetention,
    RuntimeExecutionMode,
    StreamExecutionEnvironment,
)
from pyflink.datastream.connectors.base import DeliveryGuarantee
from pyflink.datastream.connectors.kafka import (
    KafkaRecordSerializationSchema,
    KafkaSink,
)
from pyflink.table import StreamTableEnvironment
from telemetry.continuous_connection import (
    MskConnection,
    flink_properties,
    parse_connection,
    source_options,
)
from telemetry.conversion_contract import json_line, json_object
from telemetry.recording_runtime import MAX_SNAPSHOT_BYTES

from live_operator import JOB_PROFILE as LIVE_JOB
from live_operator import LiveOperator, validate_live_config
from recording_operator import RecordingOperator, validate_config

_RETAINED = re.compile(r"(?P<job>[0-9a-f]{32})/chk-(?P<id>[1-9][0-9]{0,8})")


def restore_point(checkpoint_path: Path, restore: str) -> tuple[Path, str]:
    """Admit only a completed checkpoint retained by an earlier job of this run.

    The new job gets its own receipt and plan names, so the original receipt
    and every retained checkpoint stay unchanged.
    """
    point = Path(restore)
    try:
        relative = point.relative_to(checkpoint_path).as_posix()
    except ValueError:
        raise ValueError("recording_job_restore_scope") from None
    match = _RETAINED.fullmatch(relative)
    if (
        match is None
        or checkpoint_path.is_symlink()
        or not checkpoint_path.is_dir()
        or point.is_symlink()
        or not (point / "_metadata").is_file()
    ):
        raise ValueError("recording_job_restore_scope")
    return point, f"restore-{match['job']}-chk-{match['id']}"


def load_config(raw_config: bytes) -> tuple[dict[str, object], bool]:
    """Validate a job configuration; return it and whether it is the live lane."""
    if len(raw_config) > MAX_SNAPSHOT_BYTES:
        raise ValueError("recording_job_config_limit")
    config = json_object(raw_config)
    live = config.get("format_version") == LIVE_JOB
    if live:
        validate_live_config(config)
    else:
        validate_config(config)
    return config, live


def pipeline_settings() -> Configuration:
    """Settings both runtimes share: process workers and stable UIDs.

    The local runtime adds checkpoints, restarts and its latency settings in
    `run`. Managed Flink refuses those from the program (its parallelism is the
    application's, 1), and the service owns checkpoints and restarts.
    """
    settings = Configuration()
    for key, value in {
        "python.execution-mode": "process",
        "table.exec.uid.generation": "ALWAYS",
        "table.exec.uid.format": "recording-<id>-<transformation>",
    }.items():
        settings.set_string(key, value)
    return settings


def build_pipeline(
    env: StreamExecutionEnvironment, config: dict[str, object], live: bool
) -> None:
    """Add the Kafka source, the association lane and the Kafka sink to `env`.

    The graph, its names and UIDs are the same in the local and the cloud
    version; only the Kafka client properties follow the configured topology.
    """
    properties = flink_properties(config)
    properties["allow.auto.create.topics"] = "false"
    env.set_runtime_mode(RuntimeExecutionMode.STREAMING)
    env.set_parallelism(1)
    env.set_max_parallelism(1)
    tables = StreamTableEnvironment.create(env)
    connection = parse_connection(config["kafka_connection"])
    if connection is None:
        raise ValueError("recording_job_connection")
    offsets = ";".join(
        f"partition:{partition},offset:0" for partition in range(connection.partitions)
    )
    tables.execute_sql(f"""
      CREATE TEMPORARY TABLE recording_input (
        record_key BYTES, payload BYTES,
        topic_name STRING METADATA FROM 'topic' VIRTUAL,
        partition_id INT METADATA FROM 'partition' VIRTUAL,
        offset_id BIGINT METADATA FROM 'offset' VIRTUAL
      ) WITH (
        'connector'='kafka', 'topic'='{config["input_topic"]}',
        {source_options(properties)},
        'properties.group.id'='{config["processing_group"]}',
        'properties.enable.auto.commit'='false',
        'properties.auto.offset.reset'='none',
        'properties.commit.offsets.on.checkpoint'='true',
        'scan.startup.mode'='specific-offsets',
        'scan.startup.specific-offsets'='{offsets}',
        'scan.parallelism'='1',
        'scan.topic-partition-discovery.interval'='0',
        'key.format'='raw', 'key.fields'='record_key', 'value.format'='raw',
        'value.fields-include'='EXCEPT_KEY'
      )
    """)
    source = tables.to_data_stream(tables.from_path("recording_input"))
    operator = LiveOperator(config) if live else RecordingOperator(config)
    lane = "live" if live else "recording"
    processed = (
        source.key_by(lambda row: lane, key_type=Types.STRING())
        .process(operator, output_type=Types.STRING())
        .set_parallelism(1)
        .name(f"{lane}-association")
        .uid(f"{lane}-association-v1")
    )
    serializer = (
        KafkaRecordSerializationSchema.builder()
        .set_topic(cast(str, config["output_topic"]))
        .set_value_serialization_schema(SimpleStringSchema())
        .build()
    )
    builder = KafkaSink.builder()
    for key, value in properties.items():
        if key != "allow.auto.create.topics":
            builder.set_property(key, value)
    sink = (
        builder.set_record_serializer(serializer)
        .set_delivery_guarantee(DeliveryGuarantee.AT_LEAST_ONCE)
        .set_property("acks", "all")
        .set_property("enable.idempotence", "true")
        .set_property("linger.ms", "0")
        .build()
    )
    processed.sink_to(sink).set_parallelism(1).name(f"{lane}-output").uid(
        f"{lane}-output-v1"
    )


def run(path: Path, restore: str | None = None) -> None:
    """Submit only to the configured remote runtime; never start a service."""
    with path.open("rb") as handle:
        config, live = load_config(handle.read(MAX_SNAPSHOT_BYTES + 1))
    if isinstance(parse_connection(config["kafka_connection"]), MskConnection):
        raise ValueError("recording_job_runtime")
    job_path = Path(cast(str, config["job_file"]))
    plan_path = job_path.with_name(f"{config['run_id']}-execution-plan.json")
    checkpoint_path = Path("/state") / f"{config['run_id']}-checkpoints"
    point: Path | None = None
    if restore is not None:
        point, tag = restore_point(checkpoint_path, restore)
        job_path = job_path.with_name(f"{config['run_id']}-job-{tag}.json")
        plan_path = job_path.with_name(f"{config['run_id']}-execution-plan-{tag}.json")
    if (
        Path("/state").is_symlink()
        or not Path("/state").is_dir()
        or (
            point is None and (checkpoint_path.exists() or checkpoint_path.is_symlink())
        )
        or job_path.exists()
        or job_path.is_symlink()
        or plan_path.exists()
        or plan_path.is_symlink()
    ):
        raise ValueError("recording_job_scope_not_fresh")
    os.environ["_python_worker_execution_mode"] = "process"
    settings = pipeline_settings()
    # A one-element bundle flushed the whole operator state to the JVM on
    # every event and capped the fleet lane at about 130 events/s (ADR-0060,
    # 2026-12-14). Bundles finish before every checkpoint barrier, so a larger
    # bundle changes latency (at most the bundle time), not state or output.
    settings.set_integer("python.fn-execution.bundle.size", 128)
    settings.set_integer("python.fn-execution.bundle.time", 50)
    for key, value in {
        "table.exec.resource.default-parallelism": "1",
        "execution.target": "remote",
        "execution.checkpointing.storage": "filesystem",
        "execution.checkpointing.dir": cast(str, config["checkpoint_directory"]),
        "restart-strategy.type": "fixed-delay",
        "restart-strategy.fixed-delay.attempts": "3",
        "restart-strategy.fixed-delay.delay": "3 s",
    }.items():
        settings.set_string(key, value)
    if point is not None:
        # Every operator state must map; the checkpoint is never claimed or removed.
        settings.set_string("execution.state-recovery.path", str(point))
        settings.set_string("execution.state-recovery.claim-mode", "NO_CLAIM")
        settings.set_string("execution.state-recovery.ignore-unclaimed-state", "false")
    env = StreamExecutionEnvironment.get_execution_environment(settings)
    env.set_buffer_timeout(10)
    env.enable_checkpointing(10_000, CheckpointingMode.EXACTLY_ONCE)
    checkpoints = env.get_checkpoint_config()
    checkpoints.set_checkpoint_timeout(120_000)
    checkpoints.set_max_concurrent_checkpoints(1)
    checkpoints.set_externalized_checkpoint_retention(
        ExternalizedCheckpointRetention.RETAIN_ON_CANCELLATION
    )
    env.add_python_file(str(Path(__file__).with_name("recording_operator.py")))
    env.add_python_file(str(Path(__file__).with_name("live_operator.py")))
    build_pipeline(env, config, live)
    plan = env.get_execution_plan()
    # Exclusive files avoid overwriting earlier evidence. An interrupted submit
    # can leave an empty job file; it is never a successful job-ID receipt.
    with job_path.open("x", encoding="utf-8") as receipt:
        with plan_path.open("x", encoding="utf-8") as handle:
            handle.write(plan)
        client = env.execute_async("bounded-recording-" + cast(str, config["run_id"]))
        job_id = str(client.get_job_id())
        if re.fullmatch(r"[0-9a-f]{32}", job_id) is None:
            raise ValueError("recording_job_id")
        receipt.write(json_line({"job_id": job_id}).decode("utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--restore",
        help="resubmit from a retained checkpoint of this run, such as "
        "/state/<run>-checkpoints/<job>/chk-<n>",
    )
    args = parser.parse_args()
    run(args.config, args.restore)
