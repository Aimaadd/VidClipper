output "alb_dns_name" {
  value = aws_lb.main.dns_name
}

output "cloudfront_domain" {
  value = aws_cloudfront_distribution.clips.domain_name
}

output "ecr_backend_url" {
  value = aws_ecr_repository.backend.repository_url
}

output "ecr_frontend_url" {
  value = aws_ecr_repository.frontend.repository_url
}

output "sqs_queue_url" {
  value = aws_sqs_queue.jobs.url
}

output "clips_bucket" {
  value = aws_s3_bucket.clips.bucket
}
