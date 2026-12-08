"""Explicit Kafka topologies: the two-host TLS lab, one private broker or MSK."""

from __future__ import annotations

import ipaddress
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

LOCAL_ENDPOINTS = frozenset(f"127.0.0.1:{port}" for port in range(19092, 19098))
LOCAL_FLINK_BOOTSTRAP = "kafka-1:9092,kafka-2:9092,kafka-3:9092"


def _object(value: object, keys: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("continuous_connection_fields")
    return cast(dict[str, object], value)


def _path(value: object) -> str:
    # These Linux client/container paths also enter Flink SQL options. Reject
    # traversal, quoting and substitution rather than accepting executable text.
    if (
        not isinstance(value, str)
        or re.fullmatch(r"/[a-zA-Z0-9_./-]+", value) is None
        or any(part in (".", "..", "") for part in value.split("/")[1:])
    ):
        raise ValueError("continuous_tls_absolute_linux_path")
    return value


@dataclass(frozen=True)
class SingleHostConnection:
    """One broker reached by its private Compose network name, without TLS.

    Plaintext is admitted only because the broker publishes no host port and
    every client shares one internal Docker network on one machine.
    """

    endpoint: str
    partitions: int
    brokers = 1
    replication_factor = 1
    min_insync_replicas = 1

    @property
    def endpoints(self) -> tuple[str, ...]:
        return (self.endpoint,)

    def native_properties(self) -> dict[str, str]:
        return {}

    def jvm_properties(self) -> dict[str, str]:
        return {}


@dataclass(frozen=True)
class Connection:
    """Validated lab topology; contains paths, never key bytes or passwords."""

    brokers = 6
    partitions = 18
    replication_factor = 2
    min_insync_replicas = 2
    endpoints: tuple[str, ...]
    ca_file: str
    certificate_file: str
    key_file: str
    truststore_file: str
    keystore_file: str
    password_file: str

    def native_properties(self) -> dict[str, str]:
        """Use librdkafka PEM options and mandatory broker identity checks."""
        return {
            "security.protocol": "SSL",
            "ssl.ca.location": self.ca_file,
            "ssl.certificate.location": self.certificate_file,
            "ssl.key.location": self.key_file,
            "enable.ssl.certificate.verification": "true",
            "ssl.endpoint.identification.algorithm": "https",
        }

    def jvm_properties(self) -> dict[str, str]:
        """Keep PKCS12 passwords in the JVM's mounted properties file."""
        secret = "${file:" + self.password_file + ":password}"
        return {
            "security.protocol": "SSL",
            "ssl.endpoint.identification.algorithm": "https",
            "ssl.truststore.type": "PKCS12",
            "ssl.truststore.location": self.truststore_file,
            "ssl.truststore.password": secret,
            "ssl.keystore.type": "PKCS12",
            "ssl.keystore.location": self.keystore_file,
            "ssl.keystore.password": secret,
            "ssl.key.password": secret,
            "config.providers": "file",
            # The pinned Flink SQL connector relocates Kafka's provider classes.
            "config.providers.file.class": (
                "org.apache.flink.kafka.shaded.org.apache.kafka.common.config.provider."
                "FileConfigProvider"
            ),
            "config.providers.file.param.allowed.paths": self.password_file,
        }


MSK_IAM_HANDLER = "telemetry.flink.MskIamCallbackHandler"
_MSK_BROKER = re.compile(
    r"b-[1-9][0-9]?\.[a-z0-9-]{1,64}\.[a-z0-9]{1,16}\.c[0-9]{1,2}"
    r"\.kafka\.[a-z]{2}(-[a-z]+)+-[0-9]\.amazonaws\.com:9098"
)


@dataclass(frozen=True)
class MskConnection:
    """The cloud version's two-broker MSK cluster: TLS with IAM authentication.

    Clients carry no password; the AWS role of the process signs each
    connection (ADR-0062). Port 9098 is MSK's IAM listener.
    """

    endpoints: tuple[str, ...]
    partitions: int
    brokers = 2
    replication_factor = 2
    # Writes continue while MSK restarts one of the two brokers (ADR-0062).
    min_insync_replicas = 1

    @property
    def region(self) -> str:
        return self.endpoints[0].split(".kafka.", 1)[1].split(".", 1)[0]

    def native_properties(self) -> dict[str, str]:
        """librdkafka SASL settings; the client adds the role-signed token."""
        return {"security.protocol": "SASL_SSL", "sasl.mechanism": "OAUTHBEARER"}

    def jvm_properties(self) -> dict[str, str]:
        """The relocated Flink SQL connector client, through the package's handler."""
        return {
            "security.protocol": "SASL_SSL",
            "sasl.mechanism": "AWS_MSK_IAM",
            "sasl.jaas.config": "software.amazon.msk.auth.iam.IAMLoginModule required;",
            "sasl.client.callback.handler.class": MSK_IAM_HANDLER,
        }


def _msk(value: dict[str, object]) -> MskConnection:
    config = _object(value, {"format_version", "endpoints", "partitions"})
    raw = config["endpoints"]
    if (
        not isinstance(raw, list)
        or len(raw) != MskConnection.brokers
        or len(set(raw)) != len(raw)
        or not all(
            isinstance(e, str) and _MSK_BROKER.fullmatch(e) is not None for e in raw
        )
    ):
        raise ValueError("continuous_connection_msk_endpoints")
    partitions = config["partitions"]
    if type(partitions) is not int or not 1 <= partitions <= 64:
        raise ValueError("continuous_connection_partitions")
    return MskConnection(tuple(cast(list[str], raw)), partitions)


def _single_host(value: dict[str, object]) -> SingleHostConnection:
    config = _object(value, {"format_version", "endpoint", "partitions"})
    endpoint = config["endpoint"]
    if (
        not isinstance(endpoint, str)
        or re.fullmatch(r"[a-z][a-z0-9-]{0,62}:[0-9]{1,5}", endpoint) is None
        or not 1024 <= int(endpoint.split(":")[1]) <= 65535
    ):
        raise ValueError("continuous_connection_endpoint")
    partitions = config["partitions"]
    if type(partitions) is not int or not 1 <= partitions <= 64:
        raise ValueError("continuous_connection_partitions")
    return SingleHostConnection(endpoint, partitions)


def parse_connection(
    value: object,
) -> Connection | SingleHostConnection | MskConnection | None:
    """Keep absent settings local; reject incomplete or downgraded split mode."""
    if value is None:
        return None
    if (
        isinstance(value, dict)
        and value.get("format_version") == "single-host-kafka-v1"
    ):
        return _single_host(cast(dict[str, object], value))
    if isinstance(value, dict) and value.get("format_version") == "msk-iam-kafka-v1":
        return _msk(cast(dict[str, object], value))
    config = _object(value, {"format_version", "endpoints", "native_tls", "flink_tls"})
    if config["format_version"] != "two-host-kafka-client-v1":
        raise ValueError("continuous_connection_version")
    raw = config["endpoints"]
    if not isinstance(raw, list) or len(raw) != 6:
        raise ValueError("continuous_connection_six_endpoints")
    endpoints: list[str] = []
    hosts: list[str] = []
    for endpoint in raw:
        if (
            not isinstance(endpoint, str)
            or re.fullmatch(r"[0-9.]+:[0-9]{1,5}", endpoint) is None
        ):
            raise ValueError("continuous_connection_endpoint")
        host, port = endpoint.split(":")
        address = ipaddress.IPv4Address(host)
        if (
            not any(
                address in ipaddress.IPv4Network(network)
                for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            )
            or not 1024 <= int(port) <= 65535
        ):
            raise ValueError("continuous_connection_private_endpoint")
        endpoints.append(endpoint)
        hosts.append(host)
    if len(set(endpoints)) != 6 or sorted(Counter(hosts).values()) != [3, 3]:
        raise ValueError("continuous_connection_host_placement")
    native = _object(config["native_tls"], {"ca_file", "certificate_file", "key_file"})
    jvm = _object(
        config["flink_tls"], {"truststore_file", "keystore_file", "password_file"}
    )
    return Connection(
        tuple(endpoints),
        *(_path(native[key]) for key in ("ca_file", "certificate_file", "key_file")),
        *(
            _path(jvm[key])
            for key in ("truststore_file", "keystore_file", "password_file")
        ),
    )


def bind_job_runtime(
    config: Mapping[str, object], prefix: str
) -> Connection | SingleHostConnection | MskConnection:
    """Bind a Flink job's configuration to its Kafka topology and checkpoint owner.

    An explicit topology is required; the legacy implicit route is refused.
    Locally the job owns its checkpoints under `/state`. On Managed Flink the
    service owns checkpoints and snapshots, so a local state path is refused.
    """
    connection = parse_connection(config.get("kafka_connection"))
    if connection is None or config.get("bootstrap") != ",".join(connection.endpoints):
        raise ValueError(f"{prefix}_connection")
    run = config.get("run_id")
    if isinstance(connection, MskConnection):
        if "checkpoint_directory" in config or "job_file" in config:
            raise ValueError(f"{prefix}_state_paths")
    elif (
        config.get("checkpoint_directory") != f"file:///state/{run}-checkpoints"
        or config.get("job_file") != f"/state/{run}-job.json"
    ):
        raise ValueError(f"{prefix}_state_paths")
    return connection


def flink_properties(config: dict[str, object]) -> dict[str, str]:
    """Select the legacy Docker route or the validated mutual-TLS route."""
    connection = parse_connection(config.get("kafka_connection"))
    if connection is None:
        return {"bootstrap.servers": LOCAL_FLINK_BOOTSTRAP}
    return {
        "bootstrap.servers": ",".join(connection.endpoints),
        **connection.jvm_properties(),
    }


def source_options(properties: dict[str, str]) -> str:
    """Quote Kafka properties as Flink SQL options, including literal file refs."""
    return ",\n".join(
        "'properties." + key.replace("'", "''") + "'='" + value.replace("'", "''") + "'"
        for key, value in properties.items()
    )
