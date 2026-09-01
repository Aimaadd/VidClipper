resource "aws_s3_bucket" "clips" {
  bucket = "${local.name}-clips"
}

resource "aws_s3_bucket_public_access_block" "clips" {
  bucket                  = aws_s3_bucket.clips.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "clips" {
  bucket = aws_s3_bucket.clips.id

  rule {
    id     = "expire-clips"
    status = "Enabled"

    filter {
      prefix = "clips/"
    }

    expiration {
      days = var.clip_retention_days
    }
  }
}

resource "aws_cloudfront_origin_access_control" "clips" {
  name                              = "${local.name}-clips"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_distribution" "clips" {
  enabled         = true
  comment         = "${local.name} clip delivery"
  price_class     = "PriceClass_100"
  is_ipv6_enabled = true

  origin {
    domain_name              = aws_s3_bucket.clips.bucket_regional_domain_name
    origin_id                = "s3-clips"
    origin_access_control_id = aws_cloudfront_origin_access_control.clips.id
  }

  default_cache_behavior {
    target_origin_id       = "s3-clips"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD", "OPTIONS"]
    cached_methods         = ["GET", "HEAD"]
    compress               = false # video is already compressed

    # AWS managed policy: CachingOptimized
    cache_policy_id = "658327ea-f89d-4fab-a63d-7e88639e58f6"
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

resource "aws_s3_bucket_policy" "clips_cloudfront" {
  bucket = aws_s3_bucket.clips.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AllowCloudFrontRead"
      Effect    = "Allow"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.clips.arn}/*"
      Condition = {
        StringEquals = { "AWS:SourceArn" = aws_cloudfront_distribution.clips.arn }
      }
    }]
  })
}
