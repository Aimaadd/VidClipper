terraform {
  required_version = ">= 1.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Remote state (P1-11). The state bucket and lock table cannot be created by
  # this configuration (chicken-and-egg), so bootstrap them ONCE with the AWS
  # CLI before running `terraform init`:
  #
  #   aws s3 mb s3://vidclipper-terraform-state --region us-east-1
  #   aws s3api put-bucket-versioning \
  #     --bucket vidclipper-terraform-state \
  #     --versioning-configuration Status=Enabled
  #   aws s3api put-public-access-block \
  #     --bucket vidclipper-terraform-state \
  #     --public-access-block-configuration \
  #     BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  #   aws dynamodb create-table \
  #     --table-name vidclipper-terraform-lock \
  #     --attribute-definitions AttributeName=LockID,AttributeType=S \
  #     --key-schema AttributeName=LockID,KeyType=HASH \
  #     --billing-mode PAY_PER_REQUEST
  #
  # If state already exists locally, migrate it: `terraform init -migrate-state`.
  # (dynamodb_table locking is used because we pin Terraform 1.5.x; the
  # S3-native `use_lockfile` alternative requires Terraform >= 1.10.)
  backend "s3" {
    bucket         = "vidclipper-terraform-state"
    key            = "prod/terraform.tfstate"
    region         = "us-east-1"
    encrypt        = true
    dynamodb_table = "vidclipper-terraform-lock"
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = var.project
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}

locals {
  name = "${var.project}-${var.environment}"
}
