# Cloud version infrastructure (M8)

Terraform for the cloud version of
[ADR-0062](../../docs/adr/0062-local-and-cloud-versions.md): the same
pipeline as the local Compose version, on Amazon MSK, Managed Service for
Apache Flink and Amazon S3, with one EC2 host for ClickHouse, Grafana, the
MAVLink gateway, the replay players and the workers. Everything is in
`eu-central-1`.

**Status:** written and validated (`terraform fmt -check`, `terraform validate`).
No plan or apply has run, and the application code does not yet run against
these services ([code changes](../../docs/adr/0062-local-and-cloud-versions.md#code-changes-the-cloud-version-needs)).
Every command below that touches AWS needs separate authorization for cloud
execution ([deployment plan](../../docs/deployment-and-terraform.md#review-validation-and-lifecycle)).

| Root | Lifetime | Creates |
| --- | --- | --- |
| `bootstrap/` | Once; local state, untracked, kept privately | The state bucket |
| `platform/` | Kept between demos | Archive bucket, data bucket (`flink-app/`, `inputs/`, `recordings/`, `evidence/`), monthly budget |
| `environment/` | Created for a demo, destroyed after | VPC, MSK (2 × `kafka.t3.small`), Managed Flink application, host (`c6a.xlarge`) and their roles |

`modules/private-bucket` is the one bucket shape all three use: private,
versioned, SSE-S3, TLS only, never emptied or destroyed by Terraform.

Workstation requirements: Terraform 1.17, short-lived AWS credentials for the
target account, the AWS CLI and its Session Manager plugin. The untracked
files are `backend.hcl` (next to this README) and each root's `*.tfvars`;
copy them from the `.example` files.

## Create the persistent part (once)

```powershell
terraform -chdir=infra/terraform/bootstrap init
terraform -chdir=infra/terraform/bootstrap plan -var-file=bootstrap.tfvars -out=bootstrap.tfplan
terraform -chdir=infra/terraform/bootstrap apply bootstrap.tfplan
```

```powershell
terraform -chdir=infra/terraform/platform init -backend-config=../backend.hcl
terraform -chdir=infra/terraform/platform plan -var-file=platform.tfvars -out=platform.tfplan
terraform -chdir=infra/terraform/platform apply platform.tfplan
```

## Each demo

1. Upload the Flink application ZIP to `flink-app/recording-job.zip` in the
   data bucket, the inputs under `inputs/` and the ULog files under
   `recordings/`. The Flink application cannot be created without the ZIP.
2. Check the MSK version string, then create the environment. MSK takes
   roughly half an hour.

   ```powershell
   aws kafka list-kafka-versions --region eu-central-1
   ```

   ```powershell
   terraform -chdir=infra/terraform/environment init -backend-config=../backend.hcl
   ```

   ```powershell
   terraform -chdir=infra/terraform/environment plan -var-file=environment.tfvars -out=environment.tfplan
   ```

   ```powershell
   terraform -chdir=infra/terraform/environment apply environment.tfplan
   ```

3. Release and run on the host (`aws ssm start-session --target <instance_id>`)
   following the [operations runbook](../../docs/guides/operations-runbook.md),
   once the cloud profile exists in the code. Forward a loopback port for
   Grafana:

   ```powershell
   aws ssm start-session --target <instance_id> --document-name AWS-StartPortForwardingSession --parameters "portNumber=13003,localPortNumber=13003"
   ```

4. Copy evidence to `evidence/`, then destroy the environment. It costs about
   0.57 USD per hour while it exists.

   ```powershell
   terraform -chdir=infra/terraform/environment destroy -var-file=environment.tfvars
   ```

   Afterwards, list remaining billable resources in the account. The archive
   and data buckets stay; the next environment rebuilds SQL from the archive.

## Upgrades

The Terraform version (`~> 1.17.0`), the AWS provider (`~> 6.74.0`), the
Kafka version and the host packages are pinned. Each root's
`.terraform.lock.hcl` holds provider hashes for Linux and Windows. To upgrade
the provider, change the constraint, run `terraform init -upgrade` and
`terraform providers lock -platform=linux_amd64 -platform=windows_amd64`, and
review a plan.
