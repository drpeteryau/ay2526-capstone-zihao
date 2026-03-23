terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    http = {
      source  = "hashicorp/http"
      version = "~> 3.0"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
    local = {
      source  = "hashicorp/local"
      version = "~> 2.0"
    }
  }
}

########################################
# Provider & Variables
########################################

provider "aws" {
  region = var.aws_region
}

variable "aws_region" {
  description = "AWS region to deploy into"
  type        = string
  default     = "ap-southeast-1"
}

variable "instance_type" {
  description = "EC2 instance type"
  type        = string
  default     = "t3.small"
}

########################################
# Data sources
########################################

# Get your current public IP to lock down SSH
data "http" "my_ip" {
  url = "https://checkip.amazonaws.com/"
}

locals {
  my_ip_cidr = "${chomp(data.http.my_ip.response_body)}/32"
}

# Use default VPC and one of its subnets
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

# Latest Ubuntu 22.04 LTS AMI (official Canonical)
data "aws_ami" "ubuntu_2204" {
  most_recent = true

  owners = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

########################################
# Security Group for SSH
########################################

resource "aws_security_group" "ansible_target" {
  name        = "ansible-target-sg"
  description = "Allow SSH from my current IP"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "SSH from my current IP"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [local.my_ip_cidr]
  }

  egress {
    description = "Allow all outbound"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name    = "ansible-target-sg"
    Role    = "sandbox"
    Project = "first_test"
  }
}

########################################
# Generate SSH Key Pair Locally
########################################

resource "tls_private_key" "ssh" {
  algorithm = "RSA"
  rsa_bits  = 4096
}

# Create AWS key pair from generated public key
resource "aws_key_pair" "generated" {
  key_name   = "ares-generated-key"
  public_key = tls_private_key.ssh.public_key_openssh

  tags = {
    Name    = "ares-generated-key"
    Project = "first_test"
  }
}

# Save the private key locally (in this module folder)
resource "local_file" "private_key" {
  content         = tls_private_key.ssh.private_key_pem
  filename        = "${path.module}/ares-generated-key.pem"
  file_permission = "0600"
}

########################################
# EC2 Instance
########################################

resource "aws_instance" "ansible_target" {
  ami                    = data.aws_ami.ubuntu_2204.id
  instance_type          = var.instance_type
  subnet_id              = data.aws_subnets.default.ids[0]
  vpc_security_group_ids = [aws_security_group.ansible_target.id]

  key_name = aws_key_pair.generated.key_name

  associate_public_ip_address = true

  tags = {
    Name    = "ansible-target-01"
    Role    = "sandbox"
    Project = "first_test"
  }
}

########################################
# Outputs
########################################

output "instance_public_ip" {
  description = "Public IP of the EC2 instance"
  value       = aws_instance.ansible_target.public_ip
}

output "ssh_private_key_path" {
  description = "Path to the generated SSH private key"
  value       = local_file.private_key.filename
}

output "ssh_command" {
  description = "Command to SSH into the instance"
  value       = "ssh -i ${local_file.private_key.filename} ubuntu@${aws_instance.ansible_target.public_ip}"
}