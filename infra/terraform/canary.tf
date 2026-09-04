# Production extractor canary (P1-1 prod half, reclassified P2).
#
# EventBridge Scheduler runs `python -m worker.canary` twice daily as a
# one-off Fargate task on the worker task definition (command override on the
# worker container; the pot-provider sidecar comes along, so YouTube probes
# get PO tokens exactly like real jobs). The canary emits a
# "VidClipper/Canary" ProbeSuccess metric (0/1) per Platform dimension, and
# the alarm below pages when the youtube probe reports failure. A canary that
# silently stops RUNNING does not page (missing data = notBreaching, chosen so
# the alarm is quiet before the first deploy) — the CI canary (canary.yml)
# remains the backstop for scheduling gaps.
#
# aws_scheduler_schedule validated cleanly on Terraform 1.5.7 + AWS provider
# 6.x, so the aws_cloudwatch_event_rule/_target fallback was not needed.

data "aws_caller_identity" "current" {}

locals {
  # Strip the ":<revision>" suffix so the schedule always launches the latest
  # ACTIVE revision — CI (deploy.yml) registers new revisions outside
  # Terraform, and pinning the Terraform-known revision would run stale code.
  worker_task_definition_family_arn = replace(
    aws_ecs_task_definition.worker.arn, "/:\\d+$/", ""
  )

  # Probe URLs forwarded to the canary process. Empty values are omitted
  # (worker.canary treats each CANARY_URL_* as optional).
  canary_env_overrides = [
    for name, value in {
      CANARY_URL_YOUTUBE = var.canary_url_youtube
      CANARY_URL_TWITCH  = var.canary_url_twitch
      CANARY_URL_KICK    = var.canary_url_kick
    } : { name = name, value = value } if value != ""
  ]
}

# ---------- Scheduler role ----------

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    # Confused-deputy protection: only schedules in this account may assume.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "canary_scheduler" {
  name               = "${local.name}-canary-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

resource "aws_iam_role_policy" "canary_scheduler" {
  name = "run-canary-task"
  role = aws_iam_role.canary_scheduler.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = ["ecs:RunTask"]
        # Any revision of the worker family, only on our cluster.
        Resource = [
          local.worker_task_definition_family_arn,
          "${local.worker_task_definition_family_arn}:*",
        ]
        Condition = {
          ArnEquals = { "ecs:cluster" = aws_ecs_cluster.main.arn }
        }
      },
      {
        Effect = "Allow"
        Action = ["iam:PassRole"]
        Resource = [
          aws_iam_role.execution.arn,
          aws_iam_role.worker_task.arn,
        ]
        Condition = {
          StringEquals = { "iam:PassedToService" = "ecs-tasks.amazonaws.com" }
        }
      },
    ]
  })
}

# The canary process publishes its per-platform ProbeSuccess metric from the
# worker task role. PutMetricData does not support resource ARNs, so the
# namespace condition is the scoping mechanism.
resource "aws_iam_role_policy" "worker_canary_metrics" {
  name = "canary-put-metric-data"
  role = aws_iam_role.worker_task.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["cloudwatch:PutMetricData"]
      Resource = "*"
      Condition = {
        StringEquals = { "cloudwatch:namespace" = "VidClipper/Canary" }
      }
    }]
  })
}

# ---------- Schedule ----------

resource "aws_scheduler_schedule" "canary" {
  name = "${local.name}-canary"
  # Twice daily, offset from the CI canary (04:23 UTC nightly) so an
  # extractor breakage shows up in whichever fires next.
  schedule_expression = "cron(23 10,22 * * ? *)"

  flexible_time_window {
    mode                      = "FLEXIBLE"
    maximum_window_in_minutes = 15
  }

  target {
    arn      = aws_ecs_cluster.main.arn
    role_arn = aws_iam_role.canary_scheduler.arn

    ecs_parameters {
      task_definition_arn = local.worker_task_definition_family_arn
      launch_type         = "FARGATE"
      # One-off probe: plain on-demand, no Spot strategy needed.
      task_count = 1

      network_configuration {
        subnets          = module.vpc.private_subnets
        security_groups  = [aws_security_group.ecs_tasks.id]
        assign_public_ip = false
      }
    }

    # RunTask overrides: same image/env/sidecars as a real worker, but the
    # worker container runs the canary module instead of the SQS loop.
    input = jsonencode({
      containerOverrides = [{
        name        = "worker"
        command     = ["python", "-m", "worker.canary"]
        environment = local.canary_env_overrides
      }]
    })

    retry_policy {
      # A single retry smooths over Fargate capacity blips; more would blur
      # the "did the probe fail?" signal the alarm relies on.
      maximum_retry_attempts       = 1
      maximum_event_age_in_seconds = 3600
    }
  }
}

# ---------- Alarm ----------

# Pages when the youtube probe (the flagship provider) reports failure.
# Statistic Minimum over 12h: any 0 datapoint in the window breaches.
# notBreaching on missing data: before the first deploy (or if the schedule
# is disabled) there is no metric at all — the CI canary covers that gap.
resource "aws_cloudwatch_metric_alarm" "canary_youtube_probe" {
  alarm_name          = "${local.name}-canary-youtube-probe"
  alarm_description   = "Production canary: YouTube extraction probe failed (VidClipper/Canary ProbeSuccess < 1)"
  namespace           = "VidClipper/Canary"
  metric_name         = "ProbeSuccess"
  statistic           = "Minimum"
  period              = 43200 # 12h — one scheduled canary run per period
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    Platform = "youtube"
  }

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
}
