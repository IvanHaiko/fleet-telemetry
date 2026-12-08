# Persistent part of the cloud version (ADR-0062): the archive, the data
# bucket and the budget. They outlive every environment; the environment root
# finds the buckets by these deterministic names.

terraform {
  required_version = "~> 1.17.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74.0"
    }
  }

  # The bucket name comes from backend.hcl (see backend.hcl.example).
  backend "s3" {
    key          = "platform/terraform.tfstate"
    region       = "eu-central-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Project   = "fleet-telemetry"
      Component = "cloud-platform"
      ManagedBy = "terraform"
    }
  }
}

locals {
  suffix = "${var.aws_account_id}-${var.region}"
}

# Canonical archive objects. Write-once by the archive worker; nothing in the
# cloud version may delete them, and Terraform refuses to destroy the bucket.
module "archive" {
  source = "../modules/private-bucket"

  name            = "fleet-telemetry-archive-${local.suffix}"
  noncurrent_days = 30
}

# releases/<release>/ (Flink package), inputs/, recordings/, runs/ and evidence/.
module "data" {
  source = "../modules/private-bucket"

  name            = "fleet-telemetry-data-${local.suffix}"
  noncurrent_days = 30
}

# Release images from scripts/release.py, tagged by commit. Immutable tags:
# a release is never rebuilt under the same name.
resource "aws_ecr_repository" "app" {
  name                 = "fleet-telemetry/app"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  encryption_configuration {
    encryption_type = "AES256"
  }

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the ten most recent releases"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}

# Account-wide, so it also catches spending outside these roots. It sends
# notifications; it does not stop resources or cap spending.
resource "aws_budgets_budget" "monthly" {
  name         = "fleet-telemetry-monthly"
  budget_type  = "COST"
  limit_amount = var.monthly_budget_usd
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = [
      { threshold = 50, type = "ACTUAL" },
      { threshold = 100, type = "ACTUAL" },
      { threshold = 100, type = "FORECASTED" },
    ]

    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value.threshold
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value.type
      subscriber_email_addresses = [var.budget_alert_email]
    }
  }
}
