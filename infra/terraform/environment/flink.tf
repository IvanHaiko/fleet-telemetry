# The recording job on Managed Service for Apache Flink 2.2 (Python 3.12),
# the same PyFlink version as the local version (ADR-0062). The service owns
# checkpoints and snapshots.

resource "aws_cloudwatch_log_group" "flink" {
  name              = "/fleet-telemetry/flink"
  retention_in_days = 7
}

resource "aws_cloudwatch_log_stream" "flink" {
  name           = "recording-job"
  log_group_name = aws_cloudwatch_log_group.flink.name
}

data "aws_iam_policy_document" "assume_flink" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["kinesisanalytics.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.aws_account_id]
    }
  }
}

resource "aws_iam_role" "flink" {
  name               = "${local.name}-flink"
  assume_role_policy = data.aws_iam_policy_document.assume_flink.json
}

data "aws_iam_policy_document" "flink" {
  statement {
    sid       = "ReadPackage"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${data.aws_s3_bucket.data.arn}/releases/*"]
  }

  # The run's job configuration, named by the FleetRun property group.
  statement {
    sid       = "ReadRunConfig"
    actions   = ["s3:GetObject"]
    resources = ["${data.aws_s3_bucket.data.arn}/runs/*"]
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
      "kafka-cluster:DescribeTopic",
      "kafka-cluster:ReadData",
      "kafka-cluster:WriteData",
    ]
    resources = [local.msk_topics]
  }

  statement {
    sid = "KafkaGroupsAndTransactions"
    actions = [
      "kafka-cluster:AlterGroup",
      "kafka-cluster:DescribeGroup",
      "kafka-cluster:AlterTransactionalId",
      "kafka-cluster:DescribeTransactionalId",
    ]
    resources = [local.msk_groups, local.msk_transactions]
  }

  # Network interfaces in the VPC; these calls have no resource-level scope.
  statement {
    sid = "VpcAccess"
    actions = [
      "ec2:CreateNetworkInterface",
      "ec2:CreateNetworkInterfacePermission",
      "ec2:DeleteNetworkInterface",
      "ec2:DescribeDhcpOptions",
      "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeSecurityGroups",
      "ec2:DescribeSubnets",
      "ec2:DescribeVpcs",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "DescribeLogs"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"]
  }

  statement {
    sid       = "WriteLogs"
    actions   = ["logs:DescribeLogStreams", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.flink.arn}:*"]
  }
}

resource "aws_iam_role_policy" "flink" {
  name   = "recording-job"
  role   = aws_iam_role.flink.id
  policy = data.aws_iam_policy_document.flink.json
}

resource "aws_kinesisanalyticsv2_application" "recording" {
  name                   = "${local.name}-recording"
  runtime_environment    = "FLINK-2_2"
  service_execution_role = aws_iam_role.flink.arn
  start_application      = var.start_flink

  application_configuration {
    application_code_configuration {
      code_content_type = "ZIPFILE"

      code_content {
        s3_content_location {
          bucket_arn = data.aws_s3_bucket.data.arn
          file_key   = "releases/${var.release}/recording-job.zip"
        }
      }
    }

    environment_properties {
      property_group {
        property_group_id = "kinesis.analytics.flink.run.options"
        property_map = {
          python  = var.flink_python_entry
          jarfile = var.flink_dependency_jar
          pyFiles = var.flink_python_files
        }
      }

      property_group {
        property_group_id = "FleetKafka"
        property_map = {
          "bootstrap.servers" = aws_msk_cluster.this.bootstrap_brokers_sasl_iam
          "security.protocol" = "SASL_SSL"
          "sasl.mechanism"    = "AWS_MSK_IAM"
        }
      }
    }

    # The local job checkpoints every 10 s, exactly once.
    flink_application_configuration {
      checkpoint_configuration {
        configuration_type            = "CUSTOM"
        checkpointing_enabled         = true
        checkpoint_interval           = 10000
        min_pause_between_checkpoints = 5000
      }

      monitoring_configuration {
        configuration_type = "CUSTOM"
        log_level          = "INFO"
        metrics_level      = "APPLICATION"
      }

      # One KPU, one ordered lane.
      parallelism_configuration {
        configuration_type   = "CUSTOM"
        parallelism          = 1
        parallelism_per_kpu  = 1
        auto_scaling_enabled = false
      }
    }

    application_snapshot_configuration {
      snapshots_enabled = true
    }

    vpc_configuration {
      subnet_ids         = aws_subnet.private[*].id
      security_group_ids = [aws_security_group.flink.id]
    }
  }

  cloudwatch_logging_options {
    log_stream_arn = aws_cloudwatch_log_stream.flink.arn
  }

  # The operations tooling adds a run's property group before each start;
  # Terraform does not revert it.
  lifecycle {
    ignore_changes = [application_configuration[0].environment_properties]
  }
}
