output "archive_bucket" {
  description = "Canonical archive used by the cloud version."
  value       = module.archive.bucket
}

output "data_bucket" {
  description = "Bucket for releases/, inputs/, recordings/, runs/ and evidence/."
  value       = module.data.bucket
}

output "app_registry" {
  description = "ECR registry host for scripts/release.py push --registry."
  value       = split("/", aws_ecr_repository.app.repository_url)[0]
}
