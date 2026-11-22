###############################################################################
# vakt analysis box (Security/code_review). Over-provisioned GPU host for
# running vakt scans in AWS instead of eng-rtx-a5000.
#
# SSH only from operator_cidr. Destroy when analysis is done:
#   tofu -chdir=terraform/vakt-analysis destroy
#
# Credentials: AWS_PROFILE=ai-pentest-test (or standard env vars).
###############################################################################

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "instance_type" {
  type    = string
  default = "g6e.2xlarge"
}

variable "availability_zone" {
  type    = string
  default = "us-east-1b"
}

# Deep Learning Base OSS Nvidia Driver GPU AMI (Ubuntu 22.04) 20261110.
variable "ami_id" {
  type    = string
  default = "ami-020971c2de8d4cbca"
}

variable "operator_cidr" {
  description = "CIDR allowed to SSH in (operator public IP /32)."
  type        = string
}

variable "ssh_public_key_path" {
  type    = string
  default = "~/.ssh/id_ed25519.pub"
}

variable "root_volume_size_gb" {
  type    = number
  default = 200
}

# Workload is restartable — spot saves ~40-60%. Interruption stops (not
# terminates) the box: EBS, model cache and clones survive; start it again
# when capacity returns.
variable "spot" {
  description = "Request a spot instance (stop-on-interruption)."
  type        = bool
  default     = true
}

# The secret is created out-of-band so the token never enters tfstate.
# Run ./seed-hf-token.sh to push it from GSM (HUGGINGFACE_API_KEY) into AWS.
# Empty disables the instance profile; setup-vakt.sh prompts for the token.
variable "hf_secret_name" {
  description = "Secrets Manager name holding the HF token. Empty = prompt at setup."
  type        = string
  default     = "vakt-analysis/hf-token"
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      project = "vakt-analysis"
      owner   = "kkron"
      ciso-project = "CISO-BUGHUNT"
    }
  }
}

data "aws_vpc" "default" {
  default = true
}

data "aws_subnet" "default_az" {
  vpc_id            = data.aws_vpc.default.id
  availability_zone = var.availability_zone
  default_for_az    = true
}

resource "aws_key_pair" "operator" {
  key_name_prefix = "vakt-analysis-"
  public_key      = file(pathexpand(var.ssh_public_key_path))
}

resource "aws_security_group" "vakt" {
  name_prefix = "vakt-analysis-"
  description = "vakt analysis: SSH from operator only"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "SSH from operator"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.operator_cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# HF token delivery: the box reads the secret itself using instance-profile
# credentials. The policy restricts GetSecretValue to requests sourced from
# this box's EIP — the token is only retrievable from the built host.
# HF tokens cannot be IP-restricted on the huggingface.co side; this is the
# closest equivalent (retrieval-side restriction).
data "aws_secretsmanager_secret" "hf_token" {
  count = var.hf_secret_name != "" ? 1 : 0
  name  = var.hf_secret_name
}

data "aws_iam_policy_document" "vakt_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "hf_token_read" {
  count = var.hf_secret_name != "" ? 1 : 0
  statement {
    sid       = "ReadHfTokenFromHostIpOnly"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [data.aws_secretsmanager_secret.hf_token[0].arn]
    condition {
      test     = "IpAddress"
      variable = "aws:SourceIp"
      values   = ["${aws_eip.vakt.public_ip}/32"]
    }
  }
}

resource "aws_iam_role" "vakt" {
  count              = var.hf_secret_name != "" ? 1 : 0
  name_prefix        = "vakt-analysis-"
  assume_role_policy = data.aws_iam_policy_document.vakt_assume.json
}

resource "aws_iam_role_policy" "hf_token_read" {
  count  = var.hf_secret_name != "" ? 1 : 0
  name   = "hf-token-read"
  role   = aws_iam_role.vakt[0].id
  policy = data.aws_iam_policy_document.hf_token_read[0].json
}

resource "aws_iam_instance_profile" "vakt" {
  count       = var.hf_secret_name != "" ? 1 : 0
  name_prefix = "vakt-analysis-"
  role        = aws_iam_role.vakt[0].name
}

resource "aws_instance" "vakt" {
  ami                         = var.ami_id
  instance_type               = var.instance_type
  subnet_id                   = data.aws_subnet.default_az.id
  key_name                    = aws_key_pair.operator.key_name
  vpc_security_group_ids      = [aws_security_group.vakt.id]
  associate_public_ip_address = true
  iam_instance_profile        = var.hf_secret_name != "" ? aws_iam_instance_profile.vakt[0].name : null

  metadata_options {
    http_tokens = "required"
  }

  dynamic "instance_market_options" {
    for_each = var.spot ? [1] : []
    content {
      market_type = "spot"
      spot_options {
        # persistent + stop: on reclaim the box stops and EC2 relaunches it
        # when capacity returns — restartable by design (one-time can't
        # use stop behavior).
        spot_instance_type             = "persistent"
        instance_interruption_behavior = "stop"
      }
    }
  }

  root_block_device {
    volume_size = var.root_volume_size_gb
    volume_type = "gp3"
    encrypted   = true
  }

  # vakt install stays in setup-vakt.sh; the HF token comes from Secrets
  # Manager via the instance profile (see hf_secret_name).
  user_data = <<-EOF
    #!/bin/bash
    apt-get update -y && apt-get install -y libopenblas0
  EOF

  tags = {
    Name = "vakt-analysis"
  }

  # The provider retries InsufficientInstanceCapacity until timeout; fail fast
  # so launch.sh can try the next AZ/type.
  timeouts {
    create = "4m"
  }
}

# Fixed public address that survives stop/start and instance replacement.
resource "aws_eip" "vakt" {
  domain = "vpc"
  tags = {
    Name = "vakt-analysis"
  }
}

resource "aws_eip_association" "vakt" {
  instance_id   = aws_instance.vakt.id
  allocation_id = aws_eip.vakt.id
}

output "instance_id" {
  value = aws_instance.vakt.id
}

output "instance_type" {
  value = aws_instance.vakt.instance_type
}

output "public_ip" {
  value = aws_eip.vakt.public_ip
}

output "hf_secret_name" {
  value = var.hf_secret_name
}
