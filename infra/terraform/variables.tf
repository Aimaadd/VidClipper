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

variable "api_image_tag" {
  description = "Docker image tag for the API/worker image in ECR"
  type        = string
  default     = "latest"
}

variable "frontend_image_tag" {
  type    = string
  default = "latest"
}

variable "api_cpu" {
  type    = number
  default = 512
}

variable "api_memory" {
  type    = number
  default = 1024
}

variable "worker_cpu" {
  type    = number
  default = 1024
}

variable "worker_memory" {
  type    = number
  default = 2048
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

variable "clerk_issuer" {
  description = "Clerk issuer URL (empty disables auth verification)"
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
