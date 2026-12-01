# Two provisioned brokers, one per private subnet, reachable only over TLS
# with IAM authentication (ADR-0062).

resource "aws_msk_configuration" "this" {
  name           = "${local.name}-kafka"
  kafka_versions = [var.kafka_version]

  # Topics are created explicitly by the initializer, as in the local
  # version. With two brokers, one may restart without stopping writes.
  server_properties = <<-PROPERTIES
    auto.create.topics.enable=false
    default.replication.factor=2
    min.insync.replicas=1
  PROPERTIES
}

resource "aws_cloudwatch_log_group" "msk" {
  name              = "/fleet-telemetry/msk"
  retention_in_days = 7
}

resource "aws_msk_cluster" "this" {
  cluster_name           = local.name
  kafka_version          = var.kafka_version
  number_of_broker_nodes = 2

  broker_node_group_info {
    instance_type   = var.broker_instance_type
    client_subnets  = aws_subnet.private[*].id
    security_groups = [aws_security_group.msk.id]

    storage_info {
      ebs_storage_info {
        volume_size = var.broker_volume_gib
      }
    }
  }

  client_authentication {
    unauthenticated = false

    sasl {
      iam = true
    }
  }

  encryption_info {
    encryption_in_transit {
      client_broker = "TLS"
      in_cluster    = true
    }
  }

  configuration_info {
    arn      = aws_msk_configuration.this.arn
    revision = aws_msk_configuration.this.latest_revision
  }

  logging_info {
    broker_logs {
      cloudwatch_logs {
        enabled   = true
        log_group = aws_cloudwatch_log_group.msk.name
      }
    }
  }
}

locals {
  # IAM resource ARNs for topics, groups and transactional IDs of this cluster.
  msk_resource_prefix = replace(aws_msk_cluster.this.arn, ":cluster/", ":%s/")
  msk_topics          = "${format(local.msk_resource_prefix, "topic")}/*"
  msk_groups          = "${format(local.msk_resource_prefix, "group")}/*"
  msk_transactions    = "${format(local.msk_resource_prefix, "transactional-id")}/*"
}
