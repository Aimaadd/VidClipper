# VidClipper infrastructure cost baseline

Rough monthly estimates for the prod stack in us-east-1 at low traffic
(minimum task counts, negligible egress). Prices drift; treat these as
order-of-magnitude planning numbers, not a bill forecast.

## Baseline (steady state, near-zero traffic)

| Line item | Config | ~$/month |
|---|---|---|
| RDS PostgreSQL | db.t4g.small, **multi-AZ**, 20 GB gp3 | ~$50 |
| NAT gateway | 1× ($0.045/hr) + $0.045/GB processed | ~$33 + egress |
| ALB | base $0.0225/hr + LCUs | ~$20 |
| ECS api | 2× 0.5 vCPU / 1 GB on-demand Fargate | ~$36 |
| ECS frontend | 2× 0.25 vCPU / 0.5 GB on-demand Fargate | ~$18 |
| ECS worker | min 1× 1 vCPU / 2 GB (base task on-demand) | ~$36 |
| S3 + CloudFront | 30-day clip lifecycle, low traffic | ~$1–5 |
| SQS / ECR / Secrets Manager / CloudWatch | 30-day logs, 20-image ECR cap | ~$3–8 |

**Total: roughly $200/month before video traffic.** Variable cost per clip is
dominated by NAT data processing (~$0.01–0.02/clip) and worker scale-out
compute.

## Levers (cheapest first, no architecture changes)

- **Worker Fargate Spot (implemented):** the worker service runs a 3:1
  Spot:on-demand `capacity_provider_strategy` with `base = 1` on-demand.
  Spot is ~70% off Fargate on-demand, so scaled-out worker fleets cost
  ~a third of before. Interruptions are safe — SQS redelivery plus the
  worker's idempotency guards handle mid-job kills.
- **`multi_az = false` for staging/dev environments:** halves RDS to ~$25.
  Keep multi-AZ in prod (it buys failover, not performance).
- **S3 gateway endpoint (implemented, P1-10):** free, keeps clip uploads and
  S3 traffic off the NAT's $0.045/GB meter.
- **NAT egress reduction (future, BACKLOG P1-10):** move worker tasks to
  public subnets with public IPs (security groups still block all ingress).
  Video downloads — the largest data flow — then bypass NAT processing
  entirely. Not implemented here; it changes the worker network posture and
  deserves its own review.
- **Log retention (`log_retention_days`, default 30):** lower for
  non-prod; CloudWatch storage is $0.03/GB-month, ingest $0.50/GB.
- **ECR lifecycle (implemented):** keeps the last 20 images per repo, capping
  storage at ~$1–2/month per repo.

## What NOT to cut

- API/frontend on-demand capacity (user-facing latency and availability).
- The worker's `base = 1` on-demand task (guarantees queue draining even
  during Spot capacity droughts).
- RDS multi-AZ in prod, deletion protection, final snapshots.
