variable "aws_account_id" {
  description = "The only AWS account this root may change."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account ID."
  }
}

variable "region" {
  description = "Region of the state bucket; the demo uses the same region."
  type        = string
  default     = "eu-central-1"
}
