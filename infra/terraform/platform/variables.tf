variable "aws_account_id" {
  description = "The only AWS account this root may change."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account ID."
  }
}

variable "region" {
  description = "Region of the buckets; the environment uses the same region."
  type        = string
  default     = "eu-central-1"
}

variable "monthly_budget_usd" {
  description = "Account-wide monthly cost budget that triggers e-mail alerts."
  type        = string
  default     = "40"
}

variable "budget_alert_email" {
  description = "Recipient of the budget alerts; set in the untracked tfvars file."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+$", var.budget_alert_email))
    error_message = "budget_alert_email must be an e-mail address."
  }
}
