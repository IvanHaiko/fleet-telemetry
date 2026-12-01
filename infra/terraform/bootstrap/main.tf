# Remote state bucket for the platform and environment roots (ADR-0062).
# Applied once with local state, which stays in this directory and out of Git.
# Its lifecycle is separate from every other resource.

terraform {
  required_version = "~> 1.17.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74.0"
    }
  }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Project   = "fleet-telemetry"
      Component = "terraform-state"
      ManagedBy = "terraform"
    }
  }
}

# Earlier state versions are the recovery path; keep them for 90 days.
module "state" {
  source = "../modules/private-bucket"

  name            = "fleet-telemetry-tfstate-${var.aws_account_id}-${var.region}"
  noncurrent_days = 90
}
