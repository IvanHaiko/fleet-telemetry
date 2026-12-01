# Disposable part of the cloud version (ADR-0062): network, MSK, the Managed
# Flink application and the host. Created for a demo and destroyed after it;
# the platform buckets must exist first.

terraform {
  required_version = "~> 1.17.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74.0"
    }
  }

  # The bucket name comes from ../backend.hcl (see backend.hcl.example).
  backend "s3" {
    key          = "environment/terraform.tfstate"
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
      Component = "cloud-environment"
      ManagedBy = "terraform"
    }
  }
}

locals {
  name   = "fleet-telemetry"
  suffix = "${var.aws_account_id}-${var.region}"
}

# Created by the platform root; a missing bucket stops the plan here.
data "aws_s3_bucket" "archive" {
  bucket = "fleet-telemetry-archive-${local.suffix}"
}

data "aws_s3_bucket" "data" {
  bucket = "fleet-telemetry-data-${local.suffix}"
}
