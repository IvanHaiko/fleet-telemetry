output "instance_id" {
  description = "Target for Session Manager."
  value       = aws_instance.host.id
}

output "ami_id" {
  description = "AMI the host was created from; set ami_id to reproduce it."
  value       = aws_instance.host.ami
}

output "kafka_bootstrap_servers" {
  description = "MSK bootstrap servers for TLS with IAM (port 9098)."
  value       = aws_msk_cluster.this.bootstrap_brokers_sasl_iam
}

output "flink_application" {
  description = "Managed Flink application name."
  value       = aws_kinesisanalyticsv2_application.recording.name
}

output "archive_bucket" {
  description = "Archive the host writes to (from the platform root)."
  value       = data.aws_s3_bucket.archive.bucket
}

output "release_image" {
  description = "Release image the host pulled at first boot."
  value       = local.release_image
}
