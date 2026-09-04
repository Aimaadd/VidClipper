# Scale workers on SQS backlog PER TASK (P2-10), not raw queue depth.
#
# The previous policy target-tracked the raw ApproximateNumberOfMessagesVisible
# with target 2 — i.e. "2 visible messages TOTAL" regardless of fleet size, so
# a 10-task fleet was already considered overloaded at 3 messages and a burst
# paid the full cold-start ramp one task at a time. This version divides the
# backlog by the number of running worker tasks via CloudWatch metric math
# inside the target-tracking policy (supported natively by Application Auto
# Scaling; validated on Terraform 1.5.7 + AWS provider 6.x, so the
# step-scaling-on-queue-age fallback from the backlog was not needed).
#
# RunningTaskCount comes from ECS Container Insights (enabled on the cluster
# in ecs.tf). If m2 reports 0 running tasks (or no datapoint yet), the
# expression falls back to the raw backlog, which still forces a scale-out
# whenever messages exist.

resource "aws_appautoscaling_target" "worker" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.worker.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = var.worker_min_count
  max_capacity       = var.worker_max_count
}

resource "aws_appautoscaling_policy" "worker_backlog_per_task" {
  name               = "${local.name}-worker-backlog-per-task"
  service_namespace  = aws_appautoscaling_target.worker.service_namespace
  resource_id        = aws_appautoscaling_target.worker.resource_id
  scalable_dimension = aws_appautoscaling_target.worker.scalable_dimension
  policy_type        = "TargetTrackingScaling"

  target_tracking_scaling_policy_configuration {
    # ~2 queued jobs per worker task before adding capacity. A worker
    # processes one job at a time, so this tolerates a small standing queue
    # without flapping while still reacting to real backlog growth.
    target_value = 2
    # Conservative scale-in: target tracking already requires 15 minutes of
    # low readings before shrinking; the cooldown adds a floor between
    # consecutive scale-ins so a lull mid-burst doesn't shed warm capacity.
    scale_in_cooldown  = 300
    scale_out_cooldown = 30

    customized_metric_specification {
      metrics {
        id          = "m1"
        label       = "Visible messages in the jobs queue"
        return_data = false

        metric_stat {
          stat = "Sum"

          metric {
            namespace   = "AWS/SQS"
            metric_name = "ApproximateNumberOfMessagesVisible"

            dimensions {
              name  = "QueueName"
              value = aws_sqs_queue.jobs.name
            }
          }
        }
      }

      metrics {
        id          = "m2"
        label       = "Running worker tasks (Container Insights)"
        return_data = false

        metric_stat {
          stat = "Average"

          metric {
            namespace   = "ECS/ContainerInsights"
            metric_name = "RunningTaskCount"

            dimensions {
              name  = "ClusterName"
              value = aws_ecs_cluster.main.name
            }

            dimensions {
              name  = "ServiceName"
              value = aws_ecs_service.worker.name
            }
          }
        }
      }

      metrics {
        id          = "e1"
        label       = "Backlog per running worker task"
        expression  = "IF(m2 > 0, m1 / m2, m1)"
        return_data = true
      }
    }
  }
}

# Alert when jobs land in the DLQ (permanently failed clips).
resource "aws_cloudwatch_metric_alarm" "dlq_not_empty" {
  alarm_name          = "${local.name}-dlq-not-empty"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]

  dimensions = {
    QueueName = aws_sqs_queue.jobs_dlq.name
  }
}
