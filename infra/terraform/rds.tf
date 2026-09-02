resource "aws_db_subnet_group" "main" {
  name       = local.name
  subnet_ids = module.vpc.private_subnets
}

resource "aws_security_group" "rds" {
  name_prefix = "${local.name}-rds-"
  vpc_id      = module.vpc.vpc_id

  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.ecs_tasks.id]
  }
}

resource "random_password" "db" {
  length  = 32
  special = false
}

resource "aws_secretsmanager_secret" "database_url" {
  name = "${local.name}/database-url"
}

resource "aws_secretsmanager_secret_version" "database_url" {
  secret_id = aws_secretsmanager_secret.database_url.id
  secret_string = format(
    "postgresql+psycopg://%s:%s@%s/%s",
    var.db_username,
    random_password.db.result,
    aws_db_instance.main.endpoint,
    var.project,
  )
}

# node-postgres form for the frontend (Better Auth runs there and connects
# with a plain postgres:// URL, not the SQLAlchemy +psycopg dialect).
resource "aws_secretsmanager_secret" "database_url_node" {
  name = "${local.name}/database-url-node"
}

resource "aws_secretsmanager_secret_version" "database_url_node" {
  secret_id = aws_secretsmanager_secret.database_url_node.id
  secret_string = format(
    "postgres://%s:%s@%s/%s",
    var.db_username,
    random_password.db.result,
    aws_db_instance.main.endpoint,
    var.project,
  )
}

resource "aws_db_instance" "main" {
  identifier     = local.name
  engine         = "postgres"
  engine_version = "16"
  instance_class = var.db_instance_class

  db_name  = var.project
  username = var.db_username
  password = random_password.db.result

  allocated_storage     = 20
  max_allocated_storage = 100
  storage_type          = "gp3"
  storage_encrypted     = true

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.rds.id]
  multi_az               = true

  backup_retention_period   = 7
  deletion_protection       = true
  skip_final_snapshot       = false
  final_snapshot_identifier = "${local.name}-final"
}
