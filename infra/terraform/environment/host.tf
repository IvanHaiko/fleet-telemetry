# The one host: ClickHouse, Grafana, the MAVLink gateway, replay players and
# the archive, serving and publisher workers (ADR-0062). It is created for one
# release and pulls that release's image at first boot; every run is a
# runbook step.

data "aws_ecr_repository" "app" {
  name = "fleet-telemetry/app"
}

locals {
  release_image = "${data.aws_ecr_repository.app.repository_url}:${var.release}"
}

data "aws_ssm_parameter" "ubuntu_noble" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

data "aws_iam_policy_document" "assume_ec2" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "host" {
  name               = "${local.name}-host"
  assume_role_policy = data.aws_iam_policy_document.assume_ec2.json
}

resource "aws_iam_role_policy_attachment" "session_manager" {
  role       = aws_iam_role.host.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "host" {
  # The registry token call has no resource-level scope.
  statement {
    sid       = "EcrToken"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "PullRelease"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [data.aws_ecr_repository.app.arn]
  }

  # Archive: conditional create and read; no delete.
  statement {
    sid       = "ListArchive"
    actions   = ["s3:ListBucket"]
    resources = [data.aws_s3_bucket.archive.arn]
  }

  statement {
    sid       = "ReadWriteArchive"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${data.aws_s3_bucket.archive.arn}/*"]
  }

  statement {
    sid       = "ListInputs"
    actions   = ["s3:ListBucket"]
    resources = [data.aws_s3_bucket.data.arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["inputs/*", "recordings/*"]
    }
  }

  statement {
    sid     = "ReadInputs"
    actions = ["s3:GetObject"]
    resources = [
      "${data.aws_s3_bucket.data.arn}/inputs/*",
      "${data.aws_s3_bucket.data.arn}/recordings/*",
    ]
  }

  # Job configurations that the Managed Flink application reads at start.
  statement {
    sid       = "WriteRunConfig"
    actions   = ["s3:PutObject"]
    resources = ["${data.aws_s3_bucket.data.arn}/runs/*"]
  }

  statement {
    sid       = "AddEvidence"
    actions   = ["s3:PutObject"]
    resources = ["${data.aws_s3_bucket.data.arn}/evidence/*"]
  }

  statement {
    sid = "KafkaCluster"
    actions = [
      "kafka-cluster:Connect",
      "kafka-cluster:DescribeCluster",
      "kafka-cluster:WriteDataIdempotently",
    ]
    resources = [aws_msk_cluster.this.arn]
  }

  statement {
    sid = "KafkaTopics"
    actions = [
      "kafka-cluster:CreateTopic",
      "kafka-cluster:DescribeTopic",
      "kafka-cluster:DescribeTopicDynamicConfiguration",
      "kafka-cluster:ReadData",
      "kafka-cluster:WriteData",
    ]
    resources = [local.msk_topics]
  }

  statement {
    sid       = "KafkaGroups"
    actions   = ["kafka-cluster:AlterGroup", "kafka-cluster:DescribeGroup"]
    resources = [local.msk_groups]
  }

  statement {
    sid = "OperateFlink"
    actions = [
      "kinesisanalytics:CreateApplicationSnapshot",
      "kinesisanalytics:DescribeApplication",
      "kinesisanalytics:ListApplicationSnapshots",
      "kinesisanalytics:StartApplication",
      "kinesisanalytics:StopApplication",
      "kinesisanalytics:UpdateApplication",
    ]
    resources = [aws_kinesisanalyticsv2_application.recording.arn]
  }

  statement {
    sid       = "ReadFlinkMetrics"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "host" {
  name   = "cloud-version"
  role   = aws_iam_role.host.id
  policy = data.aws_iam_policy_document.host.json
}

resource "aws_iam_instance_profile" "host" {
  name = "${local.name}-host"
  role = aws_iam_role.host.name
}

resource "aws_instance" "host" {
  ami                    = coalesce(var.ami_id, nonsensitive(data.aws_ssm_parameter.ubuntu_noble.value))
  instance_type          = var.instance_type
  subnet_id              = aws_subnet.public.id
  vpc_security_group_ids = [aws_security_group.host.id]
  iam_instance_profile   = aws_iam_instance_profile.host.name
  monitoring             = false

  instance_initiated_shutdown_behavior = "stop"

  # IMDSv2 only. The workers run in containers and authenticate to S3 and MSK
  # with this role, which needs a hop limit of 2; the role's scope above is
  # the boundary.
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gib
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/host-setup.sh.tftpl", {
    docker_version     = var.docker_version
    containerd_version = var.containerd_version
    buildx_version     = var.buildx_version
    compose_version    = var.compose_version
    uv_version         = var.uv_version
    region             = var.region
    release_image      = local.release_image
  })

  # A new release gets a new host. ClickHouse state on it is rebuilt from the
  # S3 archive, the recovery boundary the cloud version exists to show.
  user_data_replace_on_change = true

  tags = { Name = "${local.name}-host", Release = var.release }

  # A newer Canonical AMI must not replace a running host; it applies to the
  # next environment.
  lifecycle {
    ignore_changes = [ami]
  }
}
