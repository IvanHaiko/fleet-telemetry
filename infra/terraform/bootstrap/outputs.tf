output "state_bucket" {
  description = "Bucket name for the backend.hcl of the platform and environment roots."
  value       = module.state.bucket
}
