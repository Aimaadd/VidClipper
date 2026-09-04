variable "project" {
  type    = string
  default = "vidclipper"
}

variable "environment" {
  type    = string
  default = "prod"
}

variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "vpc_cidr" {
  type    = string
  default = "10.0.0.0/16"
}

variable "az_count" {
  type    = number
  default = 2
}

# Image tags exist only to seed the FIRST task definition revision. After the
# initial apply, CI (deploy.yml) registers new revisions pinned to immutable
# ${GITHUB_SHA} tags and rolls the services; Terraform does not manage
# rollouts. Push a "bootstrap" tag once before the first apply (or set these
# to any existing SHA tag). Re-applying with the default after CI has deployed
# would register a revision pointing back at the bootstrap image — set these
# to the currently deployed SHA before applying if that matters.
variable "api_image_tag" {
  description = "Bootstrap-only image tag for the API/worker image in ECR; CI manages rollouts thereafter (P1-11)"
  type        = string
  default     = "bootstrap"
}

variable "frontend_image_tag" {
  description = "Bootstrap-only image tag for the frontend image in ECR; CI manages rollouts thereafter (P1-11)"
  type        = string
  default     = "bootstrap"
}

variable "api_cpu" {
  type    = number
  default = 512
}

variable "api_memory" {
  type    = number
  default = 1024
}

# 2 vCPU / 4 GB (a valid Fargate combination: 2048 CPU allows 4096–16384 MB)
# for the vertical-render + caption feature: those jobs run faster-whisper
# transcription plus a full 9:16 re-encode on CPU, roughly doubling the
# per-job compute vs the old stream-copy-dominated workload. The default
# 20 GiB Fargate ephemeral storage is untouched — model weights ship in the
# image and 5-minute-max clips stay far below it.
variable "worker_cpu" {
  type    = number
  default = 2048
}

variable "worker_memory" {
  type    = number
  default = 4096
}

variable "worker_min_count" {
  type    = number
  default = 1
}

variable "worker_max_count" {
  type    = number
  default = 20
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.small"
}

variable "db_username" {
  type    = string
  default = "vidclipper"
}

variable "domain_name" {
  description = "Public domain for the app (e.g. vidclipper.example.com). Required when acm_certificate_arn is set; used to build the public HTTPS base URL."
  type        = string
  default     = ""
}

variable "acm_certificate_arn" {
  description = "ACM certificate ARN for the ALB HTTPS listener. When empty, the ALB serves plain HTTP on port 80 (pre-launch behavior); when set, a 443 listener is created and port 80 becomes a 301 redirect."
  type        = string
  default     = ""
}

# Social-provider OAuth client IDs. Public identifiers, safe as plain env;
# the matching secrets live in Secrets Manager (see secrets.tf) and are set
# out-of-band. Empty until each provider app is registered (docs/SSO-SETUP.md).
variable "google_client_id" {
  description = "Google OAuth client ID (Better Auth login + YouTube upload)"
  type        = string
  default     = ""
}

variable "tiktok_client_key" {
  description = "TikTok OAuth client key"
  type        = string
  default     = ""
}

variable "x_client_id" {
  description = "X (Twitter) OAuth client ID"
  type        = string
  default     = ""
}

variable "twitch_client_id" {
  description = "Twitch OAuth client ID (login/linking only)"
  type        = string
  default     = ""
}

variable "kick_client_id" {
  description = "Kick OAuth client ID (login/linking only)"
  type        = string
  default     = ""
}

# Public identifier only — safe as plain env. The matching app SECRET is
# never a Terraform variable: it lives in Secrets Manager
# ("<name>/instagram-app-secret", see secrets.tf) and is set out-of-band.
# Empty leaves the Instagram connect flow disabled (docs/SSO-SETUP.md).
variable "instagram_app_id" {
  description = "Meta app ID for the Instagram Business Login connect flow (empty disables it)"
  type        = string
  default     = ""
}

variable "cors_origins" {
  description = "Comma-separated allowed origins for the API. Leave empty to default to the public base URL (https://<domain_name> when a certificate is configured, otherwise the ALB's HTTP URL)."
  type        = string
  default     = ""
}

variable "clip_retention_days" {
  description = "Days before clips are deleted from S3"
  type        = number
  default     = 30
}

variable "alert_email" {
  description = "Email address subscribed to the alerts SNS topic. Empty skips the subscription (the topic still exists so alarms have a target). The recipient must confirm the subscription email before notifications flow."
  type        = string
  default     = ""
}

variable "pot_provider_image" {
  description = "bgutil PO token companion sidecar image (P0-6). Keep the tag in step with the bgutil-ytdlp-pot-provider pin in backend/requirements.txt."
  type        = string
  default     = "brainicism/bgutil-ytdlp-pot-provider:1.3.2"
}

# Probe URLs for the production extractor canary (canary.tf). Defaults track
# the CI canary targets in .github/workflows/canary.yml — keep them in step.
# Empty disables that platform's probe (worker.canary treats each as optional).
variable "canary_url_youtube" {
  description = "YouTube URL probed by the scheduled production canary"
  type        = string
  default     = "https://www.youtube.com/watch?v=jNQXAC9IVRw" # "Me at the zoo", never going away
}

variable "canary_url_twitch" {
  description = "Twitch URL probed by the scheduled production canary (highlights persist; plain VODs rotate)"
  type        = string
  default     = "https://www.twitch.tv/videos/2517956781"
}

variable "canary_url_kick" {
  description = "Kick URL probed by the scheduled production canary (Kick VODs rotate — refresh periodically)"
  type        = string
  default     = "https://kick.com/xqc/videos/62085598-8a11-424e-a827-171a0c8db6ae"
}

variable "log_retention_days" {
  description = "CloudWatch log retention for ECS app logs"
  type        = number
  default     = 30
}
