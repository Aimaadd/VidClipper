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
| ECS worker | min 1× 2 vCPU / 4 GB (base task on-demand) | ~$72 |
| S3 + CloudFront | 30-day clip lifecycle, low traffic | ~$1–5 |
| SQS / ECR / Secrets Manager / CloudWatch | 30-day logs, 20-image ECR cap | ~$3–8 |
| Extractor canary | EventBridge Scheduler 2×/day → one-off Fargate worker task (~minutes each) + 1 custom metric + 1 alarm | <$1 |

**Total: roughly $235/month before video traffic.** Variable cost per clip is
dominated by NAT data processing (~$0.01–0.02/clip) and worker scale-out
compute.

## Vertical clips + captions (faster-whisper)

The 9:16 vertical-render feature with burned-in captions changes worker
economics; these are the heavy, paid-tier jobs:

- **Worker task is now 2 vCPU / 4 GB** (was 1 vCPU / 2 GB): whisper
  transcription plus a full re-encode run on CPU. The base on-demand task
  roughly doubles to ~$72/month (reflected in the table above).
- **Higher per-clip CPU time:** a vertical+caption clip transcribes the audio
  (faster-whisper "small", int8) and re-encodes the video instead of stream
  copying, so each job burns several times the task-seconds of a plain clip —
  scale-out compute per clip rises accordingly. Plain 16:9 clips keep the
  cheap stream-copy path.
- **Bigger image:** the whisper model (~0.5 GB) is baked into the backend
  image at build time (no runtime HuggingFace download). ECR storage per
  image grows but stays capped by the 20-image lifecycle policy (~$1–3/month
  extra); ECR pulls from ECS in-region are free, though task cold starts pull
  a larger image.
- **Spot still applies:** the 3:1 Spot:on-demand strategy is unchanged, so
  scaled-out vertical-render capacity still costs ~a third of on-demand.
  Mid-transcription interruptions remain safe via SQS redelivery.

## P2 infra pass (SG scoping, autoscaling, prod canary)

Cost-relevant notes from the P2-2/P2-10/canary changes:

- **Production canary (canary.tf): negligible.** EventBridge Scheduler
  invocations are ~free at 2/day; each run is a single 2 vCPU / 4 GB Fargate
  task alive for a few minutes (fractions of a cent per run), plus one custom
  CloudWatch metric namespace and one alarm (~$0.40/month combined). Well
  under $1/month total.
- **Autoscaling now targets backlog-per-task (P2-10), not raw queue depth.**
  Fleet cost behavior improves at both ends: bursts scale out proportionally
  to real backlog instead of paying the cold-start ramp one task at a time,
  and a large fleet no longer over-scales because "2 visible messages total"
  looked like overload. Scale-in cooldown rose 120s → 300s — worst case a few
  extra warm task-minutes after a burst, cheap insurance against flapping.
  The metric math uses Container Insights `RunningTaskCount` (Container
  Insights was already enabled; no new cost).
- **Task SG scoped to 8000/3000 (P2-2):** security-only, no cost impact.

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
