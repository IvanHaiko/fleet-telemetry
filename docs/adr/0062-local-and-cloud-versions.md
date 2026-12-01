# ADR-0062: A local and a cloud version of the same pipeline

**Status:** Proposed, 2026-12-01. Opens the optional M8 stage of
[ADR-0004](0004-local-first-and-terraform.md) and the
[deployment plan](../deployment-and-terraform.md#terraform-scope-and-entry-gate).
Terraform source exists under [`infra/terraform/`](../../infra/terraform/README.md)
and passes `fmt` and `validate`. No plan or apply has run, no AWS resource
exists, and the application code does not yet run against the cloud services.

## Problem

The maintainer wants two versions of the fleet telemetry pipeline:

- **Local.** The Docker Compose profile that exists today. It remains the
  development environment, the CI target and the reference that every
  result is compared with.
- **Cloud.** The same pipeline on managed AWS services: Amazon MSK for
  Kafka, Amazon Managed Service for Apache Flink, and Amazon S3 for the
  archive. It must replay 1 to 10 recorded PX4 logs as a fleet
  ([ADR-0060](0060-recorded-flights-as-virtual-vehicles.md)) as a
  reproducible remote demo in `eu-central-1`, as cheaply as is sufficient.
  The one remaining virtual machine is capped at 8 GiB of memory.

A single EC2 host running the Compose project was considered first and
rejected by the maintainer: it moves the local version to another computer
and demonstrates no managed service.

## Decision

### One pipeline, two runtime profiles

Both versions run the same code, the same contracts and the same Flink job.
Identity, measurement time, units, provenance and the mapping versions do not
depend on the profile. **The same input produces the same facts by content
hash in both versions**; that equality is the acceptance check for the cloud
version.

Pure normalization and calculation stay untouched. Only the transport and
operations edges differ, selected by an explicit runtime profile:

| Concern | Local | Cloud |
| --- | --- | --- |
| Kafka | One KRaft broker 4.4.0 in Compose, plaintext on a private network | MSK Provisioned, 2 × `kafka.t3.small`, Kafka 4.1, TLS and IAM authentication |
| Flink | Session cluster in Compose; the job owns checkpoints under `/state` and chooses its restore point | Managed Flink 2.2 (Python 3.12), 1 KPU; the service owns checkpoints and snapshots |
| Archive | SeaweedFS on loopback with static keys | Amazon S3 with the host role ([ADR-0020](0020-bounded-tests-and-s3-archive.md)) |
| Serving and dashboards | ClickHouse and Grafana in Compose | The same images on one EC2 host |
| Source | Replay players and the MAVLink gateway in Compose | The same containers on the EC2 host |
| Operations | Flink REST and Docker on the workstation | Managed Flink API, CloudWatch and Docker on the host, through Session Manager |
| Lifecycle | `start`, `stop`, `resume` | `terraform apply` and `destroy` around each demo |

### Cloud shape: a persistent platform and a disposable environment

MSK cannot be stopped, only deleted, and costs about as much idle as busy.
The cloud version is therefore split by lifetime:

- **`platform` (kept).** The archive bucket, a data bucket for release
  packages, inputs, recordings and evidence, the ECR repository of release
  images, and the monthly budget. These cost cents per month and outlive
  every environment.
- **`environment` (created for a demo, destroyed after).** The VPC, MSK,
  the Managed Flink application and the EC2 host.

Because the archive outlives the environment, the next environment can
rebuild its SQL state from S3. That is the independent archive and restore
boundary the deployment plan names as the purpose of a cloud stage.

### Release: one commit, one image

Development and tests happen in the local version, where the checkout is
bind-mounted and a change needs no rebuild. The cloud version only receives
releases:

- `scripts/release.py build` refuses a working tree that differs from
  `HEAD`, builds `fleet-telemetry/app:<first 12 digits of the commit>` from
  `git archive` of that commit (`runtime/release/Dockerfile`), and checks in
  a container without network that every Python service imports and that the
  image reports the same commit. The image holds the worker wheels of
  `runtime/recording/Dockerfile`, pymavlink 2.4.50 from `uv.lock`, and the
  source at `/workspace`. Because the context is `git archive`, private run
  directories and credentials cannot enter it.
- Setting `RECORDING_APP_IMAGE` runs the nine Python services of the local
  profile from that image instead of the checkout (`compose/release.yml`), so
  the image is tested locally before it is deployed. Flink, ClickHouse,
  Grafana and SeaweedFS are unchanged in that mode.
- `scripts/release.py push` pushes the image to ECR. Deploying is
  `terraform apply -var release=<12 digits>`: the host is replaced, pulls the
  image at first boot and copies its `/workspace` as the operator checkout,
  and Managed Flink switches to `releases/<release>/recording-job.zip`.

### Network and access

- MSK and Managed Flink run in two private subnets in two zones, without a
  route to the internet and without a NAT gateway.
- The host runs in one public subnet with a public IPv4 address for outbound
  traffic only. Its security group has **no inbound rules**; it allows
  outbound TCP 80 and 443, and 9098 to MSK.
- MSK accepts only TLS with IAM authentication on port 9098, from the host's
  and the Flink application's security groups.
- A free S3 gateway endpoint carries S3 traffic from both subnets.
- The operator reaches Grafana and the panel on the host's loopback through
  Session Manager port forwarding. There is no SSH key and no open port.
- IMDSv2 is required. The workers run in containers and use the host role
  for S3 and MSK, which needs a hop limit of 2; the role's scope is the
  boundary.

### Permissions

No stored passwords: every client authenticates with its IAM role.

- **Host role.** Pull release images; read and write the archive without
  delete; read `inputs/` and `recordings/`; add objects under `evidence/`;
  create, read
  and write topics and consumer groups on the one cluster; describe, start,
  stop, update and snapshot the one Flink application; Session Manager.
- **Flink role.** Read the application package, read and write topics and
  transactional IDs on the one cluster, manage its network interfaces in the
  VPC, and write its log stream.

### Sizing

- **MSK.** Two brokers are the minimum across two zones. `kafka.t3.small` is
  AWS's development size; the fleet demo publishes about 28 events per second.
  Replication factor 2 with `min.insync.replicas=1` keeps writes going if one
  broker restarts.
- **Managed Flink.** One KPU (1 vCPU, 4 GiB) with parallelism 1 matches the
  ordered recording lane; the service adds one KPU for orchestration.
- **Host: `c6a.xlarge`,** 4 vCPUs and 8 GiB, x86-64. Without Kafka, Flink and
  SeaweedFS it carries ClickHouse (peak 1,736 MiB), Grafana (up to 721), the
  three workers at up to 512 MiB each, the gateway and up to 8 players. The
  three workers poll at 100 % of one CPU each, so 2 vCPUs are not enough.
  Terraform's `instance_type` validation enforces the 8 GiB cap.

### Cost

Prices are third-party or US list figures; verify them for `eu-central-1`
against the AWS price list before the first apply.

| Item | While the environment exists |
| --- | --- |
| MSK, 2 × `kafka.t3.small` and 2 × 10 GiB | about 0.10 USD/h |
| Managed Flink, 2 KPU × 0.13 EUR | about 0.28 USD/h |
| EC2 `c6a.xlarge`, public IPv4, 30 GiB gp3 | about 0.18 USD/h |
| **Environment** | **about 0.57 USD/h** |

With 20 demo hours and eight create-and-destroy cycles of about an hour
each, a month costs about **17 USD**, plus cents for the platform buckets.
An environment left running costs about **14 USD per day, 415 USD per
month**. The account-wide budget is 40 USD per month and alerts by e-mail at
50 % and 100 % actual and 100 % forecast. A budget alert is a notification,
not a spending limit; `destroy` after the demo is the control.

### Teardown

`terraform destroy` on `environment` removes MSK with its topics, the Flink
application with its snapshots, the host with its volumes, and the network.
Evidence to keep goes to `evidence/` first. The archive and data buckets stay
in `platform`; the archive bucket has `prevent_destroy`, and neither bucket
is emptied automatically. The state bucket is removed only as a separate
decision.

## Code changes the cloud version needs

The release image and the release mode exist (2026-12-01). The local version
keeps working unchanged after each remaining step, and each step gets its own
check:

1. **Archive on Amazon S3.** `runtime/s3/boto_transport.py` deliberately
   accepts only `http://127.0.0.1:<port>` endpoints, static keys, and refuses
   ambient AWS credentials. The cloud profile needs an explicit mode with the
   regional endpoint and the role's credentials, without weakening the local
   refusal, and the conditional-create behaviour of
   [ADR-0021](0021-bounded-archive-format.md) and
   [ADR-0024](0024-m4-storage-compatibility.md) must be checked on S3 itself.
2. **Kafka over TLS with IAM.** `telemetry/continuous_connection.py` already
   selects a topology by `format_version`; an MSK topology is added next to
   the single-host and two-host ones. The confluent-kafka workers and the
   topic initializer need SASL OAUTHBEARER with an MSK token provider, which
   adds `aws-msk-iam-sasl-signer-python` to the release image.
3. **Flink job on Managed Flink.** `runtime/pyflink/recording_job.py` builds
   the pipeline and submits it in one function that also owns the `/state`
   checkpoints, the restore point and the receipt files. The pipeline is
   separated from the local submission, and a Managed Flink entry point reads
   the run's configuration from the runtime properties. The package needs one
   dependency JAR with the Kafka connector and `aws-msk-iam-auth`, and that
   is the open technical question: the local job uses the relocated SQL
   connector of [ADR-0023](0023-bounded-kafka-enumerator-backport.md), while
   the IAM callback handler implements the unrelocated Kafka interface. The
   JAR has to be built so that both use the same Kafka classes, and the
   ADR-0023 enumerator backport has to stay in it.
4. **Operations.** Status, health and the panel read the Flink job through
   the Managed Flink API and CloudWatch instead of the REST port.

## What the cloud version must establish

1. Facts equal to the local reference by content hash, for one F09 interval
   and for a fleet session.
2. A Managed Flink restart from a snapshot without lost or repeated facts.
   The recovery results of ADR-0053 and ADR-0055 were measured on the local
   Flink and do not carry over.
3. A new environment that rebuilds SQL from the S3 archive of an earlier one.
4. Plan and apply records, a second plan without changes, a denied request
   outside each role's scope, and a teardown with a residual-resource check.

Open risks to resolve on the way:

- **Kafka 4.1 versus 4.4.0** locally. The clients are compatible; broker
  behaviour the recovery evidence relies on is checked again.
- **Managed Flink in a VPC without NAT.** Logging and package access are
  expected to work through the service and the S3 endpoint; the first apply
  confirms it.
- **Ten logs.** ADR-0060 allows at most 8 concurrent vehicles. Ten logs
  play in two sessions or need a measured run that raises the bound.
- **The MSK version string** (`4.1.x.kraft` assumed) is checked with
  `aws kafka list-kafka-versions` before the first plan.

## Alternatives

- **One EC2 host with the Compose project.** About 8.5 USD per month, but it
  shows no managed service. The maintainer rejected it.
- **MSK Serverless.** No broker sizing, but about 0.75 USD per cluster-hour
  plus partition-hours, several times the provisioned brokers.
- **MSK Express brokers.** Start at `m7g.large`; about four times the cost
  for throughput the demo does not need.
- **Kinesis Data Streams instead of Kafka.** Cheaper at rest, but a
  different source contract and connector; the local and cloud versions
  would no longer share a transport.
- **Flink on EMR or EKS.** Self-operated Flink on AWS; Kubernetes is outside
  version 1.
- **SASL/SCRAM instead of IAM.** No new client libraries, but passwords in
  Secrets Manager and a customer-managed KMS key.
- **Amazon Managed Grafana.** Requires IAM Identity Center and a per-user
  fee; the Grafana container is kept on the host.

## Consequences

The project gains a cloud version that reviewers recognise (MSK, Managed
Flink, S3, IAM, Terraform), at about 17 USD per month of demos, while the
local version stays the reference and the default. The two versions share
every contract, so a difference in facts is a defect, not a configuration
choice. The price is a second set of transport and operations edges to keep
tested, a cloud acceptance run after every change to those edges, and an
environment that must be destroyed after each demo.
