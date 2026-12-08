variable "aws_account_id" {
  description = "The only AWS account this root may change."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account ID."
  }
}

variable "region" {
  description = "Region of every environment resource; equal to the platform's."
  type        = string
  default     = "eu-central-1"
}

variable "availability_zones" {
  description = "Two zones for the private MSK and Flink subnets; the host uses the first."
  type        = list(string)
  default     = ["eu-central-1a", "eu-central-1b"]

  validation {
    condition     = length(var.availability_zones) == 2
    error_message = "availability_zones must list exactly two zones."
  }
}

# --- MSK -------------------------------------------------------------------

variable "kafka_version" {
  description = "MSK Kafka version; check with `aws kafka list-kafka-versions` before the first plan."
  type        = string
  default     = "4.1.x.kraft"
}

variable "broker_instance_type" {
  description = "MSK broker size; two brokers, one per zone. KRaft clusters need at least kafka.m5.large or kafka.m7g.large."
  type        = string
  default     = "kafka.m7g.large"
}

variable "broker_volume_gib" {
  description = "EBS storage per broker."
  type        = number
  default     = 10
}

# --- Release ---------------------------------------------------------------

# One commit is one release (scripts/release.py): the image
# fleet-telemetry/app:<release> in ECR and releases/<release>/ in the data
# bucket. Changing it replaces the host and redeploys the Flink package.
variable "release" {
  description = "First 12 hex digits of the released commit."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{12}$", var.release))
    error_message = "release must be the 12-digit commit prefix scripts/release.py prints."
  }
}

# --- Managed Flink ---------------------------------------------------------

variable "flink_python_entry" {
  description = "Python entry point inside the application ZIP."
  type        = string
  default     = "runtime/pyflink/managed_recording_job.py"
}

variable "flink_python_files" {
  description = "Python modules for the UDF workers inside the ZIP; the service refuses them from the program."
  type        = string
  default     = "lib/pyflink-python.zip"
}

variable "flink_dependency_jar" {
  description = "Dependency JAR inside the ZIP: the ADR-0023 Kafka connector and aws-msk-iam-auth."
  type        = string
  default     = "lib/pyflink-dependencies.jar"
}

variable "start_flink" {
  description = "Start the Flink application on apply; the runbook normally starts it per run."
  type        = bool
  default     = false
}

# --- Host ------------------------------------------------------------------

# ADR-0062: x86-64 and at most 8 GiB of memory. c6a.xlarge is the cheapest
# 4-vCPU type without CPU credits; the three polling workers need 3 CPUs.
variable "instance_type" {
  description = "Host type; limited to x86-64 types with at most 8 GiB."
  type        = string
  default     = "c6a.xlarge"

  validation {
    condition = contains([
      "c6a.xlarge", "c5a.xlarge", "c6i.xlarge", "c7a.xlarge",
      "m6a.large", "t3a.large", "t3.large",
    ], var.instance_type)
    error_message = "instance_type must be one of the x86-64 types with at most 8 GiB listed in ADR-0062."
  }
}

variable "ami_id" {
  description = "Ubuntu 24.04 AMI to pin; null uses Canonical's current AMI."
  type        = string
  default     = null
}

variable "root_volume_gib" {
  description = "Encrypted gp3 root volume: OS, ClickHouse, Grafana, workers and up to 10 logs."
  type        = number
  default     = 30

  validation {
    condition     = var.root_volume_gib >= 20 && var.root_volume_gib <= 100
    error_message = "root_volume_gib must be between 20 and 100."
  }
}

# Host packages, pinned and held. A change applies to a newly created host.
variable "docker_version" {
  description = "docker-ce and docker-ce-cli package version from Docker's noble repository."
  type        = string
  default     = "5:29.10.1-1~ubuntu.24.04~noble"
}

variable "containerd_version" {
  description = "containerd.io package version."
  type        = string
  default     = "2.4.2-4~ubuntu.24.04~noble"
}

variable "buildx_version" {
  description = "docker-buildx-plugin package version."
  type        = string
  default     = "0.39.1-1~ubuntu.24.04~noble"
}

variable "compose_version" {
  description = "docker-compose-plugin package version."
  type        = string
  default     = "5.8.1-1~ubuntu.24.04~noble"
}

variable "uv_version" {
  description = "uv release for the host's operator environment (README pins 0.11.19)."
  type        = string
  default     = "0.11.19"
}
