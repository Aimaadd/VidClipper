resource "aws_ecs_cluster" "main" {
  name = local.name

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

# Fargate Spot for cost savings on the worker fleet (see the worker service
# below). Associating providers with the cluster does not affect the api and
# frontend services, which keep launch_type = "FARGATE".
resource "aws_ecs_cluster_capacity_providers" "main" {
  cluster_name       = aws_ecs_cluster.main.name
  capacity_providers = ["FARGATE", "FARGATE_SPOT"]
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/${local.name}"
  retention_in_days = var.log_retention_days
}

# ---------- Security groups ----------

resource "aws_security_group" "alb" {
  name_prefix = "${local.name}-alb-"
  vpc_id      = module.vpc.vpc_id

  ingress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "ecs_tasks" {
  name_prefix = "${local.name}-tasks-"
  vpc_id      = module.vpc.vpc_id

  # Scoped to the two ports the ALB actually targets (P2-2): the api
  # container listens on 8000, the frontend on 3000. Worker tasks accept no
  # ingress at all (they share this SG but nothing routes to them). The
  # pot-provider sidecar (4416) is reached over localhost inside the task's
  # network namespace, never through the SG.
  ingress {
    description     = "api from ALB"
    from_port       = 8000
    to_port         = 8000
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }

  ingress {
    description     = "frontend from ALB"
    from_port       = 3000
    to_port         = 3000
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ---------- IAM ----------

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${local.name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "execution_secrets" {
  name = "read-secrets"
  role = aws_iam_role.execution.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = ["secretsmanager:GetSecretValue"]
      Resource = [
        aws_secretsmanager_secret.database_url.arn,
        aws_secretsmanager_secret.database_url_node.arn,
        aws_secretsmanager_secret.better_auth_secret.arn,
        aws_secretsmanager_secret.google_client_secret.arn,
        aws_secretsmanager_secret.tiktok_client_secret.arn,
        aws_secretsmanager_secret.x_client_secret.arn,
        aws_secretsmanager_secret.twitch_client_secret.arn,
        aws_secretsmanager_secret.kick_client_secret.arn,
        aws_secretsmanager_secret.instagram_app_secret.arn,
      ]
    }]
  })
}

resource "aws_iam_role" "api_task" {
  name               = "${local.name}-api-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy" "api_task" {
  name = "api-permissions"
  role = aws_iam_role.api_task.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = [aws_sqs_queue.jobs.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${aws_s3_bucket.clips.arn}/*"]
      },
    ]
  })
}

resource "aws_iam_role" "worker_task" {
  name               = "${local.name}-worker-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy" "worker_task" {
  name = "worker-permissions"
  role = aws_iam_role.worker_task.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:GetQueueAttributes",
          # Visibility heartbeat during long jobs (P1-9).
          "sqs:ChangeMessageVisibility",
          # Reconciliation sweep re-enqueues stale queued jobs (P0-5).
          "sqs:SendMessage",
        ]
        Resource = [aws_sqs_queue.jobs.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = ["${aws_s3_bucket.clips.arn}/*"]
      },
    ]
  })
}

# ---------- Load balancer ----------

resource "aws_lb" "main" {
  name               = local.name
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = module.vpc.public_subnets
}

resource "aws_lb_target_group" "api" {
  name        = "${local.name}-api"
  port        = 8000
  protocol    = "HTTP"
  vpc_id      = module.vpc.vpc_id
  target_type = "ip"

  health_check {
    path                = "/healthz"
    healthy_threshold   = 2
    unhealthy_threshold = 3
    interval            = 15
  }
}

resource "aws_lb_target_group" "frontend" {
  name        = "${local.name}-frontend"
  port        = 3000
  protocol    = "HTTP"
  vpc_id      = module.vpc.vpc_id
  target_type = "ip"

  health_check {
    path                = "/"
    healthy_threshold   = 2
    unhealthy_threshold = 3
    interval            = 15
  }
}

# HTTPS is gated on an ACM certificate (var.acm_certificate_arn):
#   - unset: port 80 forwards to the app (pre-launch behavior, unchanged)
#   - set:   port 443 serves TLS and port 80 is a 301 redirect to HTTPS
locals {
  https_enabled = var.acm_certificate_arn != ""

  # Canonical origin for browsers. Drives CORS defaults (and can be reused for
  # anything else that needs the public URL).
  public_base_url = local.https_enabled ? "https://${var.domain_name}" : "http://${aws_lb.main.dns_name}"

  cors_origins = var.cors_origins != "" ? var.cors_origins : local.public_base_url
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"

  # Exactly one of these dynamic blocks renders, keyed on https_enabled.
  dynamic "default_action" {
    for_each = local.https_enabled ? [] : [1]
    content {
      type             = "forward"
      target_group_arn = aws_lb_target_group.frontend.arn
    }
  }

  dynamic "default_action" {
    for_each = local.https_enabled ? [1] : []
    content {
      type = "redirect"
      redirect {
        port        = "443"
        protocol    = "HTTPS"
        status_code = "HTTP_301"
      }
    }
  }
}

# Only exists while the ALB is HTTP-only. Once HTTPS is enabled the port-80
# default action is a blanket 301 redirect, which also covers /api/* and
# /healthz, so this rule becomes redundant and is removed.
resource "aws_lb_listener_rule" "api" {
  count = local.https_enabled ? 0 : 1

  listener_arn = aws_lb_listener.http.arn
  priority     = 10

  condition {
    path_pattern {
      values = ["/api/*", "/healthz"]
    }
  }

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api.arn
  }
}

# Preserve state addressing from before the rule became conditional.
moved {
  from = aws_lb_listener_rule.api
  to   = aws_lb_listener_rule.api[0]
}

resource "aws_lb_listener" "https" {
  count = local.https_enabled ? 1 : 0

  load_balancer_arn = aws_lb.main.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.acm_certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.frontend.arn
  }

  lifecycle {
    precondition {
      condition     = var.domain_name != ""
      error_message = "domain_name must be set when acm_certificate_arn is set (it is used for the public base URL and CORS defaults)."
    }
  }
}

resource "aws_lb_listener_rule" "api_https" {
  count = local.https_enabled ? 1 : 0

  listener_arn = aws_lb_listener.https[0].arn
  priority     = 10

  condition {
    path_pattern {
      values = ["/api/*", "/healthz"]
    }
  }

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api.arn
  }
}

# ---------- Task definitions ----------

locals {
  backend_env = [
    { name = "AWS_REGION", value = var.aws_region },
    { name = "S3_BUCKET", value = aws_s3_bucket.clips.bucket },
    { name = "SQS_QUEUE_URL", value = aws_sqs_queue.jobs.url },
    { name = "CLIP_CDN_BASE_URL", value = "https://${aws_cloudfront_distribution.clips.domain_name}" },
    # Better Auth runs in the frontend (same origin); the api verifies its
    # session JWTs against its JWKS at {BETTER_AUTH_URL}/api/auth/jwks.
    { name = "BETTER_AUTH_URL", value = local.public_base_url },
    { name = "CORS_ORIGINS", value = local.cors_origins },
    # OAuth client ids for refreshing linked-provider publish tokens (worker)
    # and reading connection scopes (api). Secrets are layered below.
    { name = "GOOGLE_CLIENT_ID", value = var.google_client_id },
    { name = "TIKTOK_CLIENT_KEY", value = var.tiktok_client_key },
    { name = "X_CLIENT_ID", value = var.x_client_id },
    # bgutil PO token companion sidecar (P0-6): awsvpc network mode shares
    # one network namespace across containers in a task, so localhost works.
    { name = "POT_PROVIDER_URL", value = "http://localhost:4416" },
  ]

  backend_secrets = [
    { name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.database_url.arn },
    # The worker refreshes linked-provider access tokens when publishing, so
    # it needs each provider's OAuth client secret. Values set out-of-band.
    { name = "GOOGLE_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.google_client_secret.arn },
    { name = "TIKTOK_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.tiktok_client_secret.arn },
    { name = "X_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.x_client_secret.arn },
  ]

  # Instagram Business Login connect flow lives entirely in the api (the
  # worker never talks to Meta), so its config is layered on top of the
  # shared backend env/secrets for the api task only.
  api_env = concat(local.backend_env, [
    { name = "INSTAGRAM_APP_ID", value = var.instagram_app_id },
    { name = "INSTAGRAM_REDIRECT_URI", value = "${local.public_base_url}/api/connect/instagram/callback" },
    { name = "FRONTEND_BASE_URL", value = local.public_base_url },
  ])

  api_secrets = concat(local.backend_secrets, [
    { name = "INSTAGRAM_APP_SECRET", valueFrom = aws_secretsmanager_secret.instagram_app_secret.arn },
  ])

  log_config = {
    logDriver = "awslogs"
    options = {
      awslogs-group         = aws_cloudwatch_log_group.app.name
      awslogs-region        = var.aws_region
      awslogs-stream-prefix = "ecs"
    }
  }

  # YouTube PO token companion (P0-6), sidecar in both api and worker tasks.
  # essential=false: if it crashes, yt-dlp degrades to tokenless requests
  # (retryable bot-check failures) instead of the whole task dying. Small
  # carve-out from the task-level cpu/memory envelope.
  pot_provider_container = {
    name         = "pot-provider"
    image        = var.pot_provider_image
    essential    = false
    cpu          = 128
    memory       = 256
    portMappings = [{ containerPort = 4416, protocol = "tcp" }]
    linuxParameters = {
      initProcessEnabled = true
    }
    logConfiguration = local.log_config
  }
}

resource "aws_ecs_task_definition" "api" {
  family                   = "${local.name}-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.api_cpu
  memory                   = var.api_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.api_task.arn

  container_definitions = jsonencode([
    {
      name             = "api"
      image            = "${aws_ecr_repository.backend.repository_url}:${var.api_image_tag}"
      essential        = true
      portMappings     = [{ containerPort = 8000, protocol = "tcp" }]
      environment      = local.api_env
      secrets          = local.api_secrets
      logConfiguration = local.log_config
    },
    local.pot_provider_container,
  ])
}

resource "aws_ecs_task_definition" "worker" {
  family                   = "${local.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.worker_cpu
  memory                   = var.worker_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.worker_task.arn

  container_definitions = jsonencode([
    {
      name             = "worker"
      image            = "${aws_ecr_repository.backend.repository_url}:${var.api_image_tag}"
      command          = ["python", "-m", "worker.main"]
      essential        = true
      environment      = local.backend_env
      secrets          = local.backend_secrets
      logConfiguration = local.log_config
    },
    local.pot_provider_container,
  ])
}

resource "aws_ecs_task_definition" "frontend" {
  family                   = "${local.name}-frontend"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn

  container_definitions = jsonencode([{
    name         = "frontend"
    image        = "${aws_ecr_repository.frontend.repository_url}:${var.frontend_image_tag}"
    essential    = true
    portMappings = [{ containerPort = 3000, protocol = "tcp" }]
    # Better Auth runs here: it needs the DB (node postgres URL), its signing
    # secret, and the social-provider OAuth client credentials for login/link.
    environment = [
      { name = "NEXT_PUBLIC_API_URL", value = local.public_base_url },
      { name = "BETTER_AUTH_URL", value = local.public_base_url },
      { name = "GOOGLE_CLIENT_ID", value = var.google_client_id },
      { name = "TIKTOK_CLIENT_KEY", value = var.tiktok_client_key },
      { name = "X_CLIENT_ID", value = var.x_client_id },
      { name = "TWITCH_CLIENT_ID", value = var.twitch_client_id },
      { name = "KICK_CLIENT_ID", value = var.kick_client_id },
    ]
    secrets = [
      { name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.database_url_node.arn },
      { name = "BETTER_AUTH_SECRET", valueFrom = aws_secretsmanager_secret.better_auth_secret.arn },
      { name = "GOOGLE_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.google_client_secret.arn },
      { name = "TIKTOK_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.tiktok_client_secret.arn },
      { name = "X_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.x_client_secret.arn },
      { name = "TWITCH_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.twitch_client_secret.arn },
      { name = "KICK_CLIENT_SECRET", valueFrom = aws_secretsmanager_secret.kick_client_secret.arn },
    ]
    logConfiguration = local.log_config
  }])
}

# ---------- Services ----------

resource "aws_ecs_service" "api" {
  name            = "api"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.api.arn
  desired_count   = 2
  launch_type     = "FARGATE"

  network_configuration {
    subnets         = module.vpc.private_subnets
    security_groups = [aws_security_group.ecs_tasks.id]
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8000
  }

  # ECS rejects services whose target group is not yet attached to an LB;
  # in HTTPS mode the api target group is attached via the 443 rule.
  depends_on = [aws_lb_listener.http, aws_lb_listener_rule.api, aws_lb_listener_rule.api_https]
}

resource "aws_ecs_service" "worker" {
  name            = "worker"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.worker.arn
  desired_count   = var.worker_min_count

  # Mostly Fargate Spot (~70% cheaper) with an on-demand floor. base = 1 on
  # FARGATE keeps at least one interruption-proof task; beyond that, tasks are
  # placed 3:1 Spot:on-demand. Spot interruptions are safe for this workload:
  # a mid-job kill leaves the SQS message in flight, the visibility timeout
  # expires, the message redelivers, and the worker's idempotency guard
  # resumes/or-restarts the job cleanly (P0-4/P1-9 semantics).
  # capacity_provider_strategy and launch_type are mutually exclusive, hence
  # no launch_type here (api/frontend keep plain FARGATE).
  capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
    base              = 1
  }

  capacity_provider_strategy {
    capacity_provider = "FARGATE_SPOT"
    weight            = 3
  }

  network_configuration {
    subnets         = module.vpc.private_subnets
    security_groups = [aws_security_group.ecs_tasks.id]
  }

  lifecycle {
    ignore_changes = [desired_count] # managed by autoscaling
  }

  depends_on = [aws_ecs_cluster_capacity_providers.main]
}

resource "aws_ecs_service" "frontend" {
  name            = "frontend"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.frontend.arn
  desired_count   = 2
  launch_type     = "FARGATE"

  network_configuration {
    subnets         = module.vpc.private_subnets
    security_groups = [aws_security_group.ecs_tasks.id]
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.frontend.arn
    container_name   = "frontend"
    container_port   = 3000
  }

  # In HTTPS mode the frontend target group is attached via the 443 listener.
  depends_on = [aws_lb_listener.http, aws_lb_listener.https]
}
