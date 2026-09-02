# Secret CONTAINERS for third-party credentials. Terraform manages only the
# container (name/ARN) so task definitions can reference it via valueFrom;
# the values are set out-of-band by an operator with
#   aws secretsmanager put-secret-value --secret-id <name> --secret-string <value>
# and therefore never touch Terraform state or variables. Setup steps and
# where each credential comes from: docs/SSO-SETUP.md.
#
# (database-url in rds.tf is the exception: its value is Terraform-generated,
# so a secret_version is managed there.)

# Clerk Backend API key (sk_...). Needed by BOTH the api (reads users'
# connected accounts) and the worker (fetches fresh per-provider OAuth
# tokens when publishing clips).
resource "aws_secretsmanager_secret" "clerk_secret_key" {
  name = "${local.name}/clerk-secret-key"
}

# Meta app secret for the Instagram Business Login connect flow. API only.
resource "aws_secretsmanager_secret" "instagram_app_secret" {
  name = "${local.name}/instagram-app-secret"
}
