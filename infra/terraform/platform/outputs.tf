output "archive_bucket" {
  description = "Canonical archive used by the cloud version."
  value       = module.archive.bucket
}

output "data_bucket" {
  description = "Bucket for flink-app/, inputs/, recordings/ and evidence/."
  value       = module.data.bucket
}
