# Two private subnets for MSK and Managed Flink, without a route to the
# internet; one public subnet for the host's outbound traffic. No NAT gateway
# and no inbound rule from outside the VPC (ADR-0062).

resource "aws_vpc" "this" {
  cidr_block           = "10.42.0.0/24"
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = { Name = local.name }
}

# Take the VPC's default security group out of use.
resource "aws_default_security_group" "this" {
  vpc_id = aws_vpc.this.id
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id

  tags = { Name = local.name }
}

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = "10.42.0.0/26"
  availability_zone       = var.availability_zones[0]
  map_public_ip_on_launch = true

  tags = { Name = "${local.name}-public" }
}

resource "aws_subnet" "private" {
  count = 2

  vpc_id            = aws_vpc.this.id
  cidr_block        = cidrsubnet("10.42.0.128/25", 1, count.index)
  availability_zone = var.availability_zones[count.index]

  tags = { Name = "${local.name}-private-${count.index}" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }

  tags = { Name = "${local.name}-public" }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id

  tags = { Name = "${local.name}-private" }
}

resource "aws_route_table_association" "private" {
  count = 2

  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# Free gateway endpoint: S3 traffic from both subnets stays inside AWS.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.public.id, aws_route_table.private.id]

  tags = { Name = "${local.name}-s3" }
}

# --- Security groups -------------------------------------------------------

resource "aws_security_group" "host" {
  name        = "${local.name}-host"
  description = "Host: no inbound; outbound HTTP, HTTPS and MSK"
  vpc_id      = aws_vpc.this.id

  tags = { Name = "${local.name}-host" }
}

resource "aws_security_group" "flink" {
  name        = "${local.name}-flink"
  description = "Managed Flink: outbound MSK and S3 only"
  vpc_id      = aws_vpc.this.id

  tags = { Name = "${local.name}-flink" }
}

resource "aws_security_group" "msk" {
  name        = "${local.name}-msk"
  description = "MSK: TLS with IAM from the host and Flink only"
  vpc_id      = aws_vpc.this.id

  tags = { Name = "${local.name}-msk" }
}

# Host: apt (80/443), Docker Hub, PyPI, GitHub, S3 and Systems Manager (443).
# DNS and time use the VPC's link-local services, which groups do not filter.
resource "aws_vpc_security_group_egress_rule" "host_https" {
  security_group_id = aws_security_group.host.id
  description       = "HTTPS"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "host_http" {
  security_group_id = aws_security_group.host.id
  description       = "HTTP for Ubuntu package mirrors"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "host_msk" {
  security_group_id            = aws_security_group.host.id
  description                  = "MSK, TLS with IAM"
  ip_protocol                  = "tcp"
  from_port                    = 9098
  to_port                      = 9098
  referenced_security_group_id = aws_security_group.msk.id
}

resource "aws_vpc_security_group_egress_rule" "flink_msk" {
  security_group_id            = aws_security_group.flink.id
  description                  = "MSK, TLS with IAM"
  ip_protocol                  = "tcp"
  from_port                    = 9098
  to_port                      = 9098
  referenced_security_group_id = aws_security_group.msk.id
}

resource "aws_vpc_security_group_egress_rule" "flink_s3" {
  security_group_id = aws_security_group.flink.id
  description       = "S3 through the gateway endpoint"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = aws_vpc_endpoint.s3.prefix_list_id
}

resource "aws_vpc_security_group_ingress_rule" "msk_from_host" {
  security_group_id            = aws_security_group.msk.id
  description                  = "Host clients"
  ip_protocol                  = "tcp"
  from_port                    = 9098
  to_port                      = 9098
  referenced_security_group_id = aws_security_group.host.id
}

resource "aws_vpc_security_group_ingress_rule" "msk_from_flink" {
  security_group_id            = aws_security_group.msk.id
  description                  = "Managed Flink"
  ip_protocol                  = "tcp"
  from_port                    = 9098
  to_port                      = 9098
  referenced_security_group_id = aws_security_group.flink.id
}
