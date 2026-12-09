output "webhook_url" {
  description = "The URL to give HighLevel. With domain_name and route53_zone_id it is your name; otherwise point your own DNS name at load_balancer_dns_name, because a certificate cannot cover an *.elb.amazonaws.com name."
  value       = var.domain_name != "" ? "${var.certificate_arn == "" ? "http" : "https"}://${var.domain_name}/" : "${var.certificate_arn == "" ? "http" : "https"}://<your DNS name for ${aws_lb.relay.dns_name}>/"
}

output "load_balancer_dns_name" {
  description = "The load balancer's own name, for a CNAME or alias record."
  value       = aws_lb.relay.dns_name
}

output "load_balancer_zone_id" {
  description = "Its hosted zone id, needed for a Route 53 alias record outside this stack."
  value       = aws_lb.relay.zone_id
}

output "ecr_repository_url" {
  description = "Push the image here before the first apply of the services."
  value       = aws_ecr_repository.relay.repository_url
}

output "database_endpoint" {
  description = "The RDS address. It is private; only the relay tasks can reach it."
  value       = aws_db_instance.relay.address
}

output "cluster_name" {
  value = aws_ecs_cluster.relay.name
}

output "web_service_name" {
  value = aws_ecs_service.web.name
}

output "worker_service_name" {
  value = aws_ecs_service.worker.name
}

output "ingest_token_secret_arn" {
  description = "Read the ingest token for the HighLevel workflow with `aws secretsmanager get-secret-value --secret-id <this>`."
  value       = aws_secretsmanager_secret.ingest_token.arn
}

output "admin_token_secret_arn" {
  value = aws_secretsmanager_secret.admin_token.arn
}

output "relay_config_secret_arn" {
  description = "Put the relay's JSON config here with `aws secretsmanager put-secret-value`; Terraform leaves it alone afterwards."
  value       = aws_secretsmanager_secret.relay_config.arn
}

output "cognito_user_pool_id" {
  description = "The user pool the relay verifies tokens against (the web task's RELAY_COGNITO_USER_POOL_ID). Invite people with `aws cognito-idp admin-create-user` and add them to the admin or member group."
  value       = aws_cognito_user_pool.relay.id
}

output "cognito_app_client_id" {
  description = "The browser app's client id (the web task's RELAY_COGNITO_APP_CLIENT_ID). It has no secret."
  value       = aws_cognito_user_pool_client.spa.id
}

output "cognito_hosted_ui_base_url" {
  description = "The hosted sign-in page. The authorize endpoint is <this>/oauth2/authorize with response_type=code and a PKCE code_challenge."
  value       = "https://${aws_cognito_user_pool_domain.relay.domain}.auth.${var.aws_region}.amazoncognito.com"
}
