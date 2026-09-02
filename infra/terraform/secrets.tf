# Secret CONTAINERS for third-party credentials. Terraform manages only the
# container (name/ARN) so task definitions can reference it via valueFrom;
# the values are set out-of-band by an operator with
#   aws secretsmanager put-secret-value --secret-id <name> --secret-string <value>
# and therefore never touch Terraform state or variables. Setup steps and
# where each credential comes from: docs/SSO-SETUP.md.
#
# (database-url secrets in rds.tf are the exception: their values are
# Terraform-generated, so their secret_versions are managed there.)

# Better Auth signing/encryption secret. Needed by the frontend task (Better
# Auth runs in the Next.js app).
resource "aws_secretsmanager_secret" "better_auth_secret" {
  name = "${local.name}/better-auth-secret"
}

# OAuth client secrets for the social providers. The worker uses them to
# refresh linked-provider access tokens when publishing; the frontend uses
# them for the Better Auth login/link flows.
resource "aws_secretsmanager_secret" "google_client_secret" {
  name = "${local.name}/google-client-secret"
}

resource "aws_secretsmanager_secret" "tiktok_client_secret" {
  name = "${local.name}/tiktok-client-secret"
}

resource "aws_secretsmanager_secret" "x_client_secret" {
  name = "${local.name}/x-client-secret"
}

# Twitch and Kick are login/linking providers only (no publishing API), so
# just the frontend (Better Auth) uses these.
resource "aws_secretsmanager_secret" "twitch_client_secret" {
  name = "${local.name}/twitch-client-secret"
}

resource "aws_secretsmanager_secret" "kick_client_secret" {
  name = "${local.name}/kick-client-secret"
}

# Meta app secret for the Instagram Business Login connect flow. API only.
resource "aws_secretsmanager_secret" "instagram_app_secret" {
  name = "${local.name}/instagram-app-secret"
}
