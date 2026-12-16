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
| Kafka | One KRaft broker 4.4.0 in Compose, plaintext on a private network | MSK Provisioned, 2 × `kafka.m7g.large`, Kafka 4.1, TLS and IAM authentication |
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

- **MSK.** Two brokers are the minimum across two zones. The fleet demo
  publishes about 28 events per second. `kafka.t3.small` was planned, but on
  2026-12-07 MSK refused it for `4.1.x.kraft` (`Unsupported InstanceType`;
  KRaft clusters start at `kafka.m5.large` or `kafka.m7g.large`). The
  maintainer chose `kafka.m7g.large` with Kafka 4.1 KRaft over `kafka.t3.small`
  with ZooKeeper-mode 3.9, to keep the broker close to the local 4.4 KRaft.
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

MSK prices are from the AWS Price List for `eu-central-1` (2026-12-07); the
others are third-party or US list figures still to verify.

| Item | While the environment exists |
| --- | --- |
| MSK, 2 × `kafka.m7g.large` (0.2445 USD/h each) and 2 × 10 GiB | about 0.49 USD/h |
| Managed Flink, 2 KPU × 0.13 EUR | about 0.28 USD/h |
| EC2 `c6a.xlarge`, public IPv4, 30 GiB gp3 | about 0.18 USD/h |
| **Environment** | **about 0.95 USD/h** |

With 20 demo hours and eight create-and-destroy cycles of about an hour
each, a month costs about **28 USD**, plus cents for the platform buckets.
An environment left running costs about **23 USD per day, 690 USD per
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

   **Role client, 2026-12-07.** `make_role_client` in `boto_transport.py`
   admits one bucket on the regional endpoint over TLS, with credentials
   only from the EC2 instance metadata service; keys, profiles and endpoint
   overrides in the environment are refused as locally, and the same guard
   refuses any request to another host and any redirect. The loopback mode
   is unchanged. A run's `storage` selects it with
   `{"credentials": "instance-role", "region", "bucket", "prefix"}` in
   `recording_config.storage`, which the recording and live workers share;
   writer and reader then use the host role, whose scope is the boundary.
   With boto3 1.43.117 and a stubbed metadata service, a PUT goes to
   `https://<bucket>.s3.eu-central-1.amazonaws.com/` with `If-None-Match: *`,
   an `eu-central-1/s3` signature and the role's session token.
2. **Kafka over TLS with IAM.** `telemetry/continuous_connection.py` already
   selects a topology by `format_version`; an MSK topology is added next to
   the single-host and two-host ones. The confluent-kafka workers and the
   topic initializer need SASL OAUTHBEARER with an MSK token provider, which
   adds `aws-msk-iam-sasl-signer-python` to the release image.

   **Kafka clients, 2026-12-07.** The `msk-iam-kafka-v1` topology gives
   librdkafka `SASL_SSL` and `OAUTHBEARER`; `runtime/continuous/kafka.py`
   adds an `oauth_cb` from `runtime/continuous/msk_token.py`, which signs
   with `aws-msk-iam-sasl-signer-python` 1.0.2 and the same
   metadata-service-only provider as the S3 role client. The signer and
   Click, its declared dependency, are hash-pinned in
   `runtime/recording/worker-requirements.txt`, which the release image
   installs. New MSK topics get replication 2 and `min.insync.replicas` 1,
   as sized above. With a stubbed metadata service the callback returns a
   presigned `kafka-cluster:Connect` request for
   `kafka.eu-central-1.amazonaws.com` with the role's session token and a
   900 s expiry; MSK's acceptance is checked on the first cloud run.

   **Conditional create on S3, 2026-12-07.** In the data bucket
   (`eu-central-1`, versioned), a PUT with `If-None-Match: *` created
   `evidence/s3-conditional-check/20261207/object-a.bin`; two later PUTs of
   different bytes to the same key returned HTTP 412 `PreconditionFailed`,
   the object still read back as the first 5 bytes, and the key kept one
   version. That is the status `ImmutableStore` treats as an existing
   object. Concurrent creates (S3 may answer 409) were not exercised;
   `ImmutableStore` already retries 409 and then reads the object back.
3. **Flink job on Managed Flink.** `runtime/pyflink/recording_job.py` builds
   the pipeline and submits it in one function that also owns the `/state`
   checkpoints, the restore point and the receipt files. The pipeline is
   separated from the local submission, and a Managed Flink entry point reads
   the run's configuration from the runtime properties. The package needs one
   dependency JAR with the Kafka connector and `aws-msk-iam-auth`. The local
   job uses the relocated SQL connector of
   [ADR-0023](0023-bounded-kafka-enumerator-backport.md), while the IAM
   callback handler implements the unrelocated Kafka interface; the relocated
   producer rejects it with a `ClassCastException`.

   **Dependency JAR, 2026-12-07.** `runtime/pyflink/java/MskIamCallbackHandler.java`
   implements the relocated interface and delegates to the library's handler;
   the interface's methods take only JDK types, so nothing crosses between
   the two Kafka namespaces. `runtime/pyflink/prepare_managed_package.py`
   merges the connector backport (byte-identical to the local image's,
   `patched_sha256` in `connector-image-pin.json`), `aws-msk-iam-auth`
   2.4.0-all, `kafka-clients` 4.2.0 (the version the connector relocates; the
   library's handler and SASL client need its interface and one exception)
   and the handler into `lib/pyflink-dependencies.jar`, and zips it with the
   job's Python sources as `recording-job.zip`. Inputs are hash-pinned in
   `managed-package.json`; two builds give the same package. An offline probe
   (`MskIamProbe.java`, placeholder credentials) constructs the relocated
   producer with the job's MSK IAM properties and gets a signed `AWS_MSK_IAM`
   first message from the SASL client; with the library's handler named
   directly, the same producer fails. A broker's acceptance is checked only
   against MSK.

   **Entry point, 2026-12-07.** `recording_job.build_pipeline` builds the
   graph, names and UIDs for both versions; `run` stays the local submission
   with its `/state` checkpoints and receipts. `managed_recording_job.py` is
   the package's entry: it reads the run's job configuration from
   `s3://<data bucket>/runs/<run>/job.json`, named by the `FleetRun`
   property group's `config_uri`, through Flink's file system. A file was
   chosen over property values because a job configuration carries the
   recording context and exceeds one property value (a minimal test
   configuration is 3 KB). The configuration must use the new
   `msk-iam-kafka-v1` topology (two brokers on port 9098, replication 2), its
   brokers must equal the `FleetKafka` group's, and it must not name a local
   checkpoint path; the service owns checkpoints, snapshots and restarts. The
   Flink role may read `runs/*` and the host role may write it. PyFlink
   2.2.1 builds the graph with an MSK configuration and the dependency jar;
   reading the object through the service's S3 file system and starting on
   Managed Flink are checked only on the first cloud start.4. **Operations.** Status, health and the panel read the Flink job through
   the Managed Flink API and CloudWatch instead of the REST port.

   **Job control, 2026-12-07.** `runtime/recording/managed_flink.py` writes a
   run's job configuration once to `runs/<run>/job.json`, names it in
   `FleetRun` while keeping Terraform's property groups, and starts the
   application without restoring a snapshot, so no state of an earlier run
   enters. `resume` restores the latest snapshot only while `FleetRun` still
   names the same run; `stop` lets the service snapshot first. It uses the
   instance role only. Still open: a cloud Compose profile for the host
   (ClickHouse, Grafana, workers, gateway and players without the local
   Kafka, Flink and SeaweedFS, whose network namespace the workers and
   ClickHouse share locally), a cloud initializer that creates MSK topics
   and writes the MSK, role-storage job and worker configurations, and the
   panel's status through this module and CloudWatch.

   **Fleet session, 2026-12-15.** The Managed Flink entry already runs the
   live lane, because `load_config` selects it by the configuration's format.
   `live_initialize` takes `--msk-bootstrap`, `--region` and
   `--archive-bucket` as `recording_initialize` does. It creates the topics
   on MSK under the cluster's own id and stores the archive under the run's
   prefix in the platform bucket through the instance role. The job
   configuration names no local checkpoint path, which Managed Flink refuses.
   `compose/cloud.yml` gains the fleet profile: the initializer, the gateway,
   both live workers, and a replay player that reads flights from
   `CLOUD_INPUTS`. They share ClickHouse's network namespace, so MAVLink
   reaches the gateway on loopback, as in the local profile.
   `live_prepare --fleet` prepares the private scope without starting
   anything. A test checks that the cloud job configuration passes the
   Managed Flink binding and that the archive configuration holds no keys.
   The fleet commands on the host are not yet a repository tool. The first
   run is recorded below (fleet of 20 flights, 2026-12-15).

   **Cloud panel, 2026-12-16.** `runtime/recording/cloud_panel.py` serves
   the local panel's page from a `panel` container in the fleet profile,
   read-only: it starts and stops nothing, and its page hides the session
   actions, the library and the history. It shares Grafana's network
   namespace, so the viewer sign-in is a loopback request inside Grafana as
   locally (`GF_AUTH_PROXY_*`, enabled with `RECORDING_PANEL_SSO`), and its
   port 18765 is published on the host's loopback beside Grafana's, reached
   through the same Session Manager port forward. Service health reads MSK
   through the workers' IAM Kafka client (cluster id, brokers, input topic
   partitions), the Managed Flink application and its run through
   `managed_flink`, its uptime, last checkpoint duration and full restarts
   from CloudWatch, the run's archive prefix in S3, ClickHouse as the
   Grafana reader over the Compose network, and Grafana's health. The
   stream counters and the vehicle rows come from the gateway, archive and
   player status files in the evidence volume, mounted read-only. All AWS
   calls use the instance role; the existing host policy already allows
   them.

## What the cloud version must establish

1. Facts equal to the local reference by content hash, for one F09 interval
   and for a fleet session.
2. A Managed Flink restart from a snapshot without lost or repeated facts.
   The recovery results of ADR-0053 and ADR-0055 were measured on the local
   Flink and do not carry over.
3. A new environment that rebuilds SQL from the S3 archive of an earlier one.
4. Plan and apply records, a second plan without changes, a denied request
   outside each role's scope, and a teardown with a residual-resource check.

### First cloud check, 2026-12-07

One environment (MSK 2 × `kafka.m7g.large`, Kafka `4.1.x.kraft`; Managed
Flink 2.2; host `c6a.xlarge`) ran the uncommitted working tree on commit
`82fbb92`. There was no release image: the host built one from that tree's
source in `inputs/`, so its first-boot receipt is absent. The fixtures of
`tests/test_recording_runtime.py` stood in for a recording.

- **MSK through IAM from Python.** In the host's container, with the
  instance role only, librdkafka authenticated with the OAUTHBEARER token,
  `Kafka.describe` found the two brokers on port 9098, and both run topics
  were created with 12 partitions.
- **Archive through the role.** An empty inventory of a new prefix and a
  missing object read as missing, on the regional TLS endpoint.
- **Job control.** `managed_flink.py start` on the host wrote
  `runs/authored-runtime/job.json` once, set `FleetRun` beside Terraform's
  groups, and started without restoring.
- **The job on Managed Flink.** It read its configuration from S3, connected
  to MSK through the IAM callback handler, and turned 10 published events
  into 6 facts equal to `process_events` on the same input
  (`sha256 69125583…` for both). This is check 1 for fixture input only,
  not yet for an F09 interval or a fleet session.
- **Stop.** `managed_flink.py stop` left the application `READY` with one
  service snapshot.

The first two starts failed and changed the package:

- The package lacked modules that `telemetry` imports
  (`runtime/flight_analytics/state.py`, `fleet_telemetry.py`,
  `telemetry_reader.py`). The builder now imports the entry from the
  extracted package alone, and the operators from the worker zip alone,
  before it writes the record.
- The service refuses program-set `python.files`, Python bundle size and
  time, `table.exec.resource.default-parallelism` and the buffer timeout
  (`MutatedConfigurationException`). Those stay in the local `run`; the
  workers' modules come from `lib/pyflink-python.zip` in the `pyFiles` run
  option, which Terraform now sets. That zip gets empty `__init__.py` files
  for namespace packages, which zipimport does not find. The UID settings
  were accepted, so graph UIDs match the local job.

Not established: a restart from the snapshot (check 2), SQL and Grafana on
the host, and an F09 or fleet run. After `terraform destroy` the environment state
was empty and no MSK cluster, Flink application, instance, NAT gateway,
Elastic IP, network interface, endpoint or volume remained; the buckets and
the ECR repository of the platform root stayed.

### Complete F09 with a snapshot restart, 2026-12-08

A second environment ran the complete F09 flight (`f09-cloud-20261208-01`,
39,758 events plus the two declared repeats, 21,054 expected facts) through
the cloud profile `compose/cloud.yml`: ClickHouse, Grafana and the F09 workers
on the host, from an image built there from the working tree's source, with
`recording_initialize --msk-bootstrap … --region … --archive-bucket …`
creating the MSK topics and an instance-role archive scope. Bundle, reference,
private scope and Grafana plugin were prepared locally as for a local run and
copied through `inputs/` in the data bucket; the private scope therefore
passed through S3 for this throwaway host.

- After 10,088 facts were SQL-visible, `managed_flink.py stop` took the
  service snapshot; publication continued into MSK while the job was stopped.
  `managed_flink.py resume` restarted it with `RESTORE_FROM_LATEST_SNAPSHOT`.
- Publisher, archive and serving workers finished; 4,659 archive objects
  were written under `archive-v1/f09-cloud-20261208-01/`.
- `recording_reconcile`: 21,054 SQL facts in 21,054 physical rows, fact hash
  set equal to the reference (`5659a5d1…`), no conflicting or repeated
  events, 21,054 output-topic records and no repeated output range: the stop
  was a clean snapshot, not a failure, so nothing was re-emitted.
- Grafana, reached through a Session Manager port forward to its loopback
  port, showed the completed run with every health check at zero violations.

Corrections found on the way: a plugin directory packed on Windows lost the
executable mode of `gpx_clickhouse_*`, so Grafana could not start it; the host
step now restores it.

Not established: recovery from a failure rather than a requested stop, the
release image from ECR at first boot, and a fleet session.

After `terraform destroy` the environment state was again empty with no
MSK cluster, Flink application, instance, NAT gateway, Elastic IP, network
interface, endpoint or volume left.

### Fleet of 20 flights, 2026-12-15

A third environment, release `f2b190abe020` (the Flink package rebuilt from
that commit; the host again built its image from the commit's source, as no
release image is in ECR), ran the fleet session `fleet-cloud-20261215-01`
with the 20 flights of the local runs (213.7 MB of ULog). The host steps
were a private operator script over SSM `send-command`, as for F09.

- **Path.** The first vehicle's facts reached ClickHouse through MSK and the
  Managed Flink live job; all 20 players were added within about two
  minutes. The gateway published 29,429 deliveries with no lost packets.
- **Freshness.** With all 20 vehicles playing, the newest SQL position fell
  behind its receipt by up to 35.8 s (median 34.9 s at the last sample) and
  the gap grew by about 1.5 s every 5 s; once most flights had ended it fell
  to 1-2.5 s. The job keeps the service's Python bundle defaults, which the
  local fix replaced with 128 elements or 50 ms (ADR-0060); the host's
  workers were not the limit (serving worker 27 % CPU, 75 MiB).
- **Pause.** One vehicle was paused for 30 s: its sent count stayed at 2,419,
  and it continued after the pause marker was cleared.
- **Snapshot stop.** With one player still running, `managed_flink.py stop`
  took a service snapshot; publication continued into MSK while the job was
  stopped, and `resume` restarted it with `RESTORE_FROM_LATEST_SNAPSHOT`,
  after which it caught up.
- **Reconciliation.** `live_reconcile`: capture covered with 29,429 captured,
  published and acknowledged deliveries and contiguous sequences; 20,323
  facts rebuilt from the S3 archive equal the 20,323 SQL fact hashes, in
  20,323 physical rows with no conflicting events or logical repeats; the
  ledgers of all 20 players equal the archive. The stop was a clean
  snapshot, so nothing was re-emitted.
- **Host.** 20 replay players took 29-56 MiB each; the host had 5.8 GiB
  available.

- **Grafana.** Through a Session Manager port forward, the fleet dashboard
  drew the altitude and battery series of all 20 vehicles and their last
  positions on the map. The Vehicles table showed Unknown, as it should for
  a completed session: it reports only live state.
- **Teardown and cost.** MSK and the Flink application were destroyed at
  03:50 UTC, after 1.2 hours; the host stayed until the screenshots and was
  destroyed with the rest at 09:05 UTC. The first destroy stopped on two
  detached network interfaces the deleted Flink application had left in a
  private subnet; after they were deleted, the state was empty and no MSK
  cluster, Flink application, instance, NAT gateway, Elastic IP, network
  interface, endpoint, volume, VPC or log group remained. At the planned
  rates this is about 1.2 USD for the full environment and 1 USD for the
  host alone; the billed amount is read from Cost Explorer a day later.

Not established: fleet freshness on Managed Flink at 20 vehicles within the
3 s live limit, and recovery from a failure rather than a requested stop.

### Cloud panel and demo recording, 2026-12-16

The environment was applied at 23:13 UTC on 2026-12-15 and destroyed at
00:21 UTC, about 1.1 hours, roughly 1.1 USD at the planned rates. The
release was the uncommitted working tree on `3fa5807` with the cloud panel,
built on the host; the Managed Flink package was still `f2b190abe020`.

- **Panel.** On the host, with the instance role, every probe answered:
  MSK as Live with 2 brokers and 12 input partitions over IAM, Managed
  Flink as Running with its uptime and last checkpoint duration from
  CloudWatch, S3 with the archived inputs, ClickHouse as the Grafana reader,
  and Grafana's health. The embedded dashboard opened with a Viewer session
  through the loopback sign-in inside Grafana's namespace. Through Session
  Manager forwards of ports 18765 and 13003 the local browser showed the
  page; the counters and the vehicle rows moved every 3 s.
- **Two runs.** `fleet-cloud-20261216-01` played all 20 flights, started
  longest first within about 30 s. A replay player refuses a flight its
  run has already declared, so a second take ran as
  `fleet-cloud-20261216-02` on the same environment after stopping the
  first run's services and its Flink job; both showed no lost packets in
  the gateway status. Neither run was reconciled against the archive: they
  were for the recording only.
- **Freshness.** With 20 vehicles the dashboard's live state showed
  positions 33 to 55 s old, so its table held values back as Unknown (the
  3 s live limit), while the time series and the map drew them. Managed
  Flink's CPU reached 99% only while the players started and stayed at 8
  to 48% afterwards, at about 130 records per second in, so one KPU is not
  shown to be the limit. The cause stays open with the freshness item
  below.
- **First boot.** cloud-init's pull of the release image from ECR failed
  again: the host's role policy names the MSK cluster, so Terraform
  attaches it only after MSK exists, about 30 minutes after the instance
  boots. The image was built on the host from the source package instead.
- **Teardown.** The destroy again stopped on one detached network interface
  the deleted Flink application left in a private subnet; after it was
  deleted the state was empty and no MSK cluster, Flink application,
  instance, NAT gateway, Elastic IP, network interface, endpoint or volume
  remained.

The video (1 minute 42 seconds) was recorded from the panel's browser window
only and is kept with the private run files, not in the repository.

Open risks to resolve on the way:

- **Kafka 4.1 versus 4.4.0** locally. The clients are compatible; broker
  behaviour the recovery evidence relies on is checked again.
- **Managed Flink in a VPC without NAT.** Logging and package access are
  expected to work through the service and the S3 endpoint; the first apply
  confirms it.
- **Ten logs.** ADR-0060 allowed at most 8 concurrent vehicles; a measured
  local run raised the bound to 20 on 2026-12-14. The cloud host's capacity
  for 20 players was measured on 2026-12-15 (above); locally they took
  699 MiB in total.
  Locally the live job now runs Python bundles of 128 elements or 50 ms
  (ADR-0060); Managed Flink refuses program-set bundle options, so the cloud
  job keeps the service defaults and its fleet freshness is measured there.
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
Flink, S3, IAM, Terraform), at about 28 USD per month of demos, while the
local version stays the reference and the default. The two versions share
every contract, so a difference in facts is a defect, not a configuration
choice. The price is a second set of transport and operations edges to keep
tested, a cloud acceptance run after every change to those edges, and an
environment that must be destroyed after each demo.
