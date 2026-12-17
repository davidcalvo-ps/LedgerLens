variable "name" {
  description = "Prefix for every staging resource."
  type        = string
  default     = "ledgerlens-staging"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,40}$", var.name))
    error_message = "name: lower-case letters, digits and dashes, 3–41 characters."
  }
}

variable "domain" {
  description = "Public host name of the staging web app (DNS CNAME to the web service)."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", var.domain))
    error_message = "domain must be a bare host name such as staging.example.com."
  }
}

variable "region" {
  description = "Render region for every resource (services reach each other privately only within one region)."
  type        = string
  default     = "frankfurt"
}

variable "image_repository" {
  description = "Registry path the CI image job pushes to, e.g. ghcr.io/<owner>."
  type        = string
}

variable "image_tag" {
  description = "Immutable image tag to deploy (the git commit SHA)."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.image_tag))
    error_message = "image_tag must be a full 40-character commit SHA; mutable tags like latest are refused."
  }
}

variable "registry_username" {
  description = "Registry user for private images; empty for public images."
  type        = string
  default     = ""
}

variable "registry_token" {
  description = "Read-only registry token for private images (TF_VAR_registry_token)."
  type        = string
  default     = ""
  sensitive   = true
}

variable "service_plan" {
  description = "Render instance plan for the services."
  type        = string
  default     = "starter"
}

variable "postgres_plan" {
  description = "Managed PostgreSQL plan (paid plans keep point-in-time recovery backups)."
  type        = string
  default     = "basic_256mb"
}

variable "postgres_version" {
  description = "Managed PostgreSQL major version (CI tests against 17)."
  type        = string
  default     = "17"
}

variable "postgres_disk_gb" {
  description = "Managed PostgreSQL disk size in GB."
  type        = number
  default     = 5
}

variable "postgres_sslmode" {
  description = "libpq sslmode for Django; config.settings.staging refuses anything weaker than require."
  type        = string
  default     = "require"

  validation {
    condition     = contains(["require", "verify-ca", "verify-full"], var.postgres_sslmode)
    error_message = "postgres_sslmode must be require, verify-ca or verify-full."
  }
}

variable "ai_provider" {
  description = "Categorization model in staging: off (default — manual review only) or mock. No hosted model yet."
  type        = string
  default     = "off"

  validation {
    condition     = contains(["off", "mock"], var.ai_provider)
    error_message = "ai_provider must be off or mock in staging."
  }
}

variable "jobs_max_attempts" {
  description = "Attempts per background job before it fails for good."
  type        = number
  default     = 3

  validation {
    condition     = var.jobs_max_attempts >= 1 && var.jobs_max_attempts <= 10
    error_message = "jobs_max_attempts must be between 1 and 10."
  }
}

variable "public_demo" {
  description = "Run this stack as the public demo: published demo accounts, data wiped and re-seeded every night (demo.tf)."
  type        = bool
  default     = false
}

variable "demo_reset_schedule" {
  description = "Cron schedule (UTC) of the public demo's nightly reset."
  type        = string
  default     = "0 4 * * *"

  validation {
    condition     = can(regex("^\\S+ \\S+ \\S+ \\S+ \\S+$", var.demo_reset_schedule))
    error_message = "demo_reset_schedule must be a five-field cron expression."
  }
}
