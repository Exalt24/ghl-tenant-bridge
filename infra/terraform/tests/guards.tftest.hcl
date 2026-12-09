# Offline guard tests: `terraform test` with a mocked AWS provider, so no account, no credentials and no network.
# Each run asserts one property a reviewer would otherwise have to find by reading the plan. tests/mutate.py breaks one guard at a time in a
# copy of the stack and requires the matching run to fail, so a test that cannot fail is caught.

mock_provider "aws" {
  # The mock fills computed strings with random text, and an IAM policy must be a JSON object, so the two policy documents get a valid stand-in.
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }

  # Likewise the provider validates ARN-shaped fields, so each resource whose arn is passed on gets a well-formed one.
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/mock/0123456789abcdef" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:targetgroup/mock/0123456789abcdef" }
  }
  mock_resource "aws_ecs_cluster" {
    defaults = { arn = "arn:aws:ecs:us-east-1:123456789012:cluster/mock" }
  }

  # The provider checks the shape of a user pool id (region, an underscore, then letters and digits), so the mocked pool gets one.
  mock_resource "aws_cognito_user_pool" {
    defaults = { id = "us-east-1_MockPool1" }
  }
}

# The two execution roles get different, well-formed ARNs, so a task wired to the wrong role is visible to the assertions below.
override_resource {
  target          = aws_iam_role.execution_web
  override_during = apply
  values          = { arn = "arn:aws:iam::123456789012:role/web-exec" }
}

override_resource {
  target          = aws_iam_role.execution_worker
  override_during = apply
  values          = { arn = "arn:aws:iam::123456789012:role/worker-exec" }
}

# The two task definitions get different ARNs too, so a service started from the other service's task definition is visible.
override_resource {
  target          = aws_ecs_task_definition.web
  override_during = apply
  values          = { arn = "arn:aws:ecs:us-east-1:123456789012:task-definition/web:1" }
}

override_resource {
  target          = aws_ecs_task_definition.worker
  override_during = apply
  values          = { arn = "arn:aws:ecs:us-east-1:123456789012:task-definition/worker:1" }
}

# Each secret gets its own ARN, so a task or a policy pointed at the wrong secret is visible to the assertions below.
override_resource {
  target          = aws_secretsmanager_secret.database_url
  override_during = apply
  values          = { arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:database_url-AbCdEf" }
}

override_resource {
  target          = aws_secretsmanager_secret.ingest_token
  override_during = apply
  values          = { arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ingest_token-AbCdEf" }
}

override_resource {
  target          = aws_secretsmanager_secret.admin_token
  override_during = apply
  values          = { arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:admin_token-AbCdEf" }
}

override_resource {
  target          = aws_secretsmanager_secret.relay_config
  override_during = apply
  values          = { arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:relay_config-AbCdEf" }
}

variables {
  vpc_id                = "vpc-0123456789abcdef0"
  public_subnet_ids     = ["subnet-0aaaaaaaaaaaaaaa1", "subnet-0bbbbbbbbbbbbbbb2"]
  private_subnet_ids    = ["subnet-0ccccccccccccccc3", "subnet-0ddddddddddddddd4"]
  image_tag             = "example"
  certificate_arn       = "arn:aws:acm:us-east-1:123456789012:certificate/00000000-0000-0000-0000-000000000000"
  cognito_domain_prefix = "ghl-relay-example-signin"
}

run "database_is_private_encrypted_and_kept" {
  command = apply

  assert {
    condition     = aws_db_instance.relay.storage_encrypted == true
    error_message = "the database storage must be encrypted"
  }
  assert {
    condition     = aws_db_instance.relay.publicly_accessible == false
    error_message = "the database must not be publicly accessible"
  }
  assert {
    condition     = aws_db_instance.relay.deletion_protection == true && aws_db_instance.relay.skip_final_snapshot == false
    error_message = "the database must have deletion protection and a final snapshot"
  }
  assert {
    condition     = aws_db_instance.relay.backup_retention_period >= 7
    error_message = "backups must be kept at least 7 days"
  }
}

run "database_accepts_only_the_task_group" {
  command = apply

  assert {
    condition     = aws_vpc_security_group_ingress_rule.db_from_tasks.cidr_ipv4 == null && aws_vpc_security_group_ingress_rule.db_from_tasks.referenced_security_group_id != null
    error_message = "the database ingress must reference the task security group, never a CIDR"
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.db_from_tasks.from_port == 5432 && aws_vpc_security_group_ingress_rule.db_from_tasks.to_port == 5432
    error_message = "the database ingress must be Postgres only"
  }
}

run "tasks_are_private_and_only_the_balancer_reaches_them" {
  command = apply

  assert {
    condition     = aws_ecs_service.web.network_configuration[0].assign_public_ip == false && aws_ecs_service.worker.network_configuration[0].assign_public_ip == false
    error_message = "no task may get a public IP"
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.tasks_from_alb.cidr_ipv4 == null && aws_vpc_security_group_ingress_rule.tasks_from_alb.referenced_security_group_id != null
    error_message = "the tasks may only be reached from the balancer's security group"
  }
}

run "no_secret_is_a_plain_environment_value" {
  command = apply

  assert {
    condition = alltrue([
      for e in jsondecode(aws_ecs_task_definition.web.container_definitions)[0].environment :
      !contains(["DATABASE_URL", "RELAY_INGEST_TOKEN", "RELAY_ADMIN_TOKEN", "RELAY_CONFIG"], e.name)
    ])
    error_message = "a secret was put in the plain environment block instead of the secrets block"
  }
  assert {
    condition = alltrue([
      for n in ["DATABASE_URL", "RELAY_INGEST_TOKEN", "RELAY_ADMIN_TOKEN", "RELAY_CONFIG"] :
      contains([for s in jsondecode(aws_ecs_task_definition.web.container_definitions)[0].secrets : s.name], n)
    ])
    error_message = "the web task must receive all four secrets from Secrets Manager"
  }
}

run "the_worker_holds_only_the_secrets_it_uses" {
  command = apply


  assert {
    condition     = join(",", sort([for s in jsondecode(aws_ecs_task_definition.worker.container_definitions)[0].secrets : s.name])) == "DATABASE_URL,RELAY_CONFIG"
    error_message = "the worker must get the database URL and the config and nothing else (no ingest or admin token)"
  }
  assert {
    condition     = aws_ecs_task_definition.worker.execution_role_arn == "arn:aws:iam::123456789012:role/worker-exec" && aws_ecs_task_definition.web.execution_role_arn == "arn:aws:iam::123456789012:role/web-exec"
    error_message = "the worker needs its own execution role so its secret access is narrower than the web task (worker ${aws_ecs_task_definition.worker.execution_role_arn}, web ${aws_ecs_task_definition.web.execution_role_arn})"
  }
}

run "passwords_are_write_only_and_never_in_state" {
  command = apply

  assert {
    condition     = aws_db_instance.relay.password == null && aws_db_instance.relay.password_wo_version == 1
    error_message = "the database password must be passed as password_wo, not password"
  }
  assert {
    condition = alltrue([
      for s in [aws_secretsmanager_secret_version.database_url, aws_secretsmanager_secret_version.ingest_token, aws_secretsmanager_secret_version.admin_token] :
      s.secret_string == null && s.secret_string_wo_version == 1
    ])
    error_message = "secret values must be write-only (secret_string_wo), not secret_string"
  }
}

run "tmp_is_a_writable_volume_under_a_read_only_root" {
  command = apply

  assert {
    condition = alltrue([
      for td in [aws_ecs_task_definition.web, aws_ecs_task_definition.worker] :
      length(td.volume) == 1 && contains([for m in jsondecode(td.container_definitions)[0].mountPoints : m.containerPath], "/tmp") && alltrue([for m in jsondecode(td.container_definitions)[0].mountPoints : m.readOnly == false]) && contains([for e in jsondecode(td.container_definitions)[0].environment : "${e.name}=${e.value}"], "HOME=/tmp")
    ])
    error_message = "with a read only root filesystem, /tmp must be a mounted volume and HOME must point at it, or gunicorn cannot start"
  }
}

run "health_checks_do_not_depend_on_the_database" {
  command = apply

  assert {
    condition     = aws_lb_target_group.web.health_check[0].path == "/livez" && aws_lb_target_group.web.health_check[0].matcher == "200" && strcontains(jsondecode(aws_ecs_task_definition.web.container_definitions)[0].healthCheck.command[1], "/livez")
    error_message = "the load balancer and the container checks must use /livez, which does not touch the database"
  }
}

run "plain_http_is_refused_unless_asked_for" {
  command = plan

  variables {
    certificate_arn = ""
  }

  expect_failures = [aws_lb_listener.http]
}

run "plain_http_when_explicitly_allowed" {
  command = apply

  variables {
    certificate_arn  = ""
    allow_plain_http = true
  }

  assert {
    condition     = aws_lb_listener.http.default_action[0].type == "forward"
    error_message = "with allow_plain_http and no certificate port 80 forwards"
  }
}

run "images_expire_and_the_web_tier_scales" {
  command = apply

  assert {
    condition     = strcontains(aws_ecr_lifecycle_policy.relay.policy, "imageCountMoreThan")
    error_message = "the image repository needs a lifecycle policy"
  }
  assert {
    condition     = aws_appautoscaling_target.web.min_capacity <= aws_appautoscaling_target.web.max_capacity && aws_appautoscaling_target.web.min_capacity >= 2
    error_message = "the web tier needs at least two tasks and a ceiling at or above the floor"
  }
}

run "worker_runs_the_worker_and_the_filesystem_is_read_only" {
  command = apply

  assert {
    condition     = jsondecode(aws_ecs_task_definition.worker.container_definitions)[0].command == ["python", "-m", "relay.worker"]
    error_message = "the worker service must start python -m relay.worker"
  }
  assert {
    condition = alltrue([
      for td in [aws_ecs_task_definition.web, aws_ecs_task_definition.worker] :
      jsondecode(td.container_definitions)[0].readonlyRootFilesystem == true && jsondecode(td.container_definitions)[0].user == "10001"
    ])
    error_message = "tasks must run as the non-root user with a read-only root filesystem"
  }
}

run "with_a_certificate_port_80_only_redirects" {
  command = apply

  assert {
    condition     = length(aws_lb_listener.https) == 1 && aws_lb_listener.http.default_action[0].type == "redirect" && aws_lb_listener.https[0].ssl_policy == "ELBSecurityPolicy-TLS13-1-2-2021-06"
    error_message = "with a certificate there must be an HTTPS listener and port 80 must redirect"
  }
}

run "without_a_certificate_there_is_no_https_listener" {
  command = apply

  variables {
    certificate_arn  = ""
    allow_plain_http = true
  }

  assert {
    condition     = length(aws_lb_listener.https) == 0 && aws_lb_listener.http.default_action[0].type == "forward"
    error_message = "without a certificate port 80 forwards and no HTTPS listener exists"
  }
}

run "subnets_in_two_zones_are_required" {
  command = plan

  variables {
    public_subnet_ids = ["subnet-0aaaaaaaaaaaaaaa1"]
  }

  expect_failures = [var.public_subnet_ids]
}

run "vendor_secrets_reach_both_services" {
  command = apply

  variables {
    vendor_secret_arns = { SLACK_URL = "arn:aws:secretsmanager:us-east-1:123456789012:secret:slack-AbCdEf" }
  }

  assert {
    condition = alltrue([
      for td in [aws_ecs_task_definition.web, aws_ecs_task_definition.worker] :
      contains([for s in jsondecode(td.container_definitions)[0].secrets : s.name], "SLACK_URL")
    ])
    error_message = "a vendor secret named in vendor_secret_arns must be injected into the web and the worker task"
  }
}

run "a_dns_name_without_a_zone_is_refused" {
  command = plan

  variables {
    domain_name = "relay.example.com"
  }

  expect_failures = [var.route53_zone_id]
}

run "services_wait_for_a_healthy_first_start" {
  command = apply

  assert {
    condition     = aws_ecs_service.web.wait_for_steady_state == true && aws_ecs_service.worker.wait_for_steady_state == true
    error_message = "both services must wait for steady state so a failed first start fails the apply"
  }
}

run "a_vendor_secret_arn_with_a_json_key_is_refused" {
  command = plan

  variables {
    vendor_secret_arns = { SLACK_URL = "arn:aws:secretsmanager:us-east-1:123456789012:secret:slack-AbCdEf:url::" }
  }

  expect_failures = [var.vendor_secret_arns]
}

run "a_web_ceiling_below_the_floor_is_refused" {
  command = plan

  variables {
    web_min_count = 4
    web_max_count = 2
  }

  expect_failures = [var.web_max_count]
}

run "every_secret_entry_points_at_its_own_secret" {
  command = apply

  assert {
    condition = alltrue([
      for s in jsondecode(aws_ecs_task_definition.web.container_definitions)[0].secrets :
      s.valueFrom == {
        DATABASE_URL       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:database_url-AbCdEf"
        RELAY_INGEST_TOKEN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ingest_token-AbCdEf"
        RELAY_ADMIN_TOKEN  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:admin_token-AbCdEf"
        RELAY_CONFIG       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:relay_config-AbCdEf"
      }[s.name]
    ])
    error_message = "each secret name in the web task must point at the secret of that name (an ingest token wired to the admin secret would give ingest callers admin rights)"
  }
  assert {
    condition = alltrue([
      for s in jsondecode(aws_ecs_task_definition.worker.container_definitions)[0].secrets :
      s.valueFrom == {
        DATABASE_URL = "arn:aws:secretsmanager:us-east-1:123456789012:secret:database_url-AbCdEf"
        RELAY_CONFIG = "arn:aws:secretsmanager:us-east-1:123456789012:secret:relay_config-AbCdEf"
      }[s.name]
    ])
    error_message = "each secret name in the worker task must point at the secret of that name"
  }
}

run "each_role_can_read_only_its_own_secrets" {
  command = apply

  assert {
    condition = (
      join(",", sort(data.aws_iam_policy_document.read_secrets_worker.statement[0].resources)) ==
      "arn:aws:secretsmanager:us-east-1:123456789012:secret:database_url-AbCdEf,arn:aws:secretsmanager:us-east-1:123456789012:secret:relay_config-AbCdEf"
    )
    error_message = "the worker's secret policy must name the database URL and the config and nothing else"
  }
  assert {
    condition     = length(data.aws_iam_policy_document.read_secrets_web.statement[0].resources) == 4
    error_message = "the web task's secret policy must name exactly its four secrets"
  }
  assert {
    condition     = aws_iam_role_policy.execution_worker_secrets.role == aws_iam_role.execution_worker.id && aws_iam_role_policy.execution_web_secrets.role == aws_iam_role.execution_web.id
    error_message = "each secret policy must be attached to its own service's role"
  }
}

run "the_load_balancer_is_protected_from_deletion" {
  command = apply

  assert {
    condition     = aws_lb.relay.enable_deletion_protection == true
    error_message = "the load balancer must have deletion protection while var.deletion_protection is true"
  }
}

run "relay_live_must_be_zero_or_one" {
  command = plan

  variables {
    relay_live = "true"
  }

  expect_failures = [var.relay_live]
}

run "each_service_runs_its_own_task_definition" {
  command = apply

  assert {
    condition     = aws_ecs_service.web.task_definition == "arn:aws:ecs:us-east-1:123456789012:task-definition/web:1" && aws_ecs_service.worker.task_definition == "arn:aws:ecs:us-east-1:123456789012:task-definition/worker:1"
    error_message = "the web service must run the web task definition and the worker service the worker one (a worker service started from the web task would serve HTTP instead of draining deliveries)"
  }
}

run "an_empty_image_tag_is_refused" {
  command = plan

  variables {
    image_tag = ""
  }

  expect_failures = [var.image_tag]
}

run "a_desired_count_outside_the_scaling_bounds_is_refused" {
  command = plan

  variables {
    web_desired_count = 9
  }

  expect_failures = [var.web_desired_count]
}

run "a_zero_task_floor_is_refused" {
  command = plan

  variables {
    web_min_count     = 0
    web_desired_count = 0
  }

  expect_failures = [var.web_min_count]
}

run "cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain" {
  command = apply

  assert {
    condition     = aws_cognito_user_pool_client.spa.generate_secret == false
    error_message = "the browser app's client must have no secret"
  }
  assert {
    condition     = toset(aws_cognito_user_pool_client.spa.allowed_oauth_flows) == toset(["code"]) && aws_cognito_user_pool_client.spa.allowed_oauth_flows_user_pool_client == true
    error_message = "the client must use the authorization code flow only (no implicit flow)"
  }
  assert {
    condition     = length(setintersection(toset(aws_cognito_user_pool_client.spa.explicit_auth_flows), toset(["ALLOW_USER_PASSWORD_AUTH", "ALLOW_ADMIN_USER_PASSWORD_AUTH", "ALLOW_CUSTOM_AUTH"]))) == 0
    error_message = "the browser client must not allow a password flow that hands the password to the page"
  }
  assert {
    condition     = !contains(aws_cognito_user_pool_client.spa.write_attributes, "custom:tenant") && contains(aws_cognito_user_pool_client.spa.read_attributes, "custom:tenant")
    error_message = "a person must not be able to write their own tenant, and the ID token must carry it"
  }
  assert {
    condition     = aws_cognito_user_pool.relay.admin_create_user_config[0].allow_admin_create_user_only == true
    error_message = "nobody may sign themselves up for the pool"
  }
  assert {
    condition     = aws_cognito_user_group.admin.name == "admin" && aws_cognito_user_group.member.name == "member" && aws_cognito_user_group.admin.precedence < aws_cognito_user_group.member.precedence
    error_message = "the pool needs an admin group that outranks a member group"
  }
  assert {
    condition     = aws_cognito_user_pool_domain.relay.domain == var.cognito_domain_prefix && aws_cognito_user_pool_domain.relay.user_pool_id == aws_cognito_user_pool.relay.id
    error_message = "the hosted sign-in domain must belong to this pool"
  }
}

run "the_web_task_gets_the_pool_and_client_ids_and_the_worker_gets_nothing_of_cognito" {
  command = apply

  assert {
    condition = alltrue([
      for e in jsondecode(aws_ecs_task_definition.web.container_definitions)[0].environment :
      e.value == (e.name == "RELAY_COGNITO_USER_POOL_ID" ? aws_cognito_user_pool.relay.id : e.name == "RELAY_COGNITO_APP_CLIENT_ID" ? aws_cognito_user_pool_client.spa.id : e.name == "RELAY_AUTH_COGNITO" ? "1" : e.value)
    ])
    error_message = "the web task's Cognito settings must come from this stack's own pool and client"
  }
  assert {
    condition = length([
      for e in jsondecode(aws_ecs_task_definition.web.container_definitions)[0].environment : e.name
      if contains(["RELAY_AUTH_COGNITO", "RELAY_COGNITO_USER_POOL_ID", "RELAY_COGNITO_APP_CLIENT_ID"], e.name)
    ]) == 3
    error_message = "the web task must receive the switch, the pool id and the app client id"
  }
  assert {
    condition = length([
      for e in jsondecode(aws_ecs_task_definition.worker.container_definitions)[0].environment : e.name
      if startswith(e.name, "RELAY_COGNITO") || e.name == "RELAY_AUTH_COGNITO"
    ]) == 0
    error_message = "the worker never answers a person and must not receive the Cognito settings"
  }
  assert {
    condition = alltrue([
      for e in jsondecode(aws_ecs_task_definition.web.container_definitions)[0].environment : e.name != "RELAY_COGNITO_JWKS_URL"
    ])
    error_message = "the emulator key address must never reach a deployed task"
  }
}

run "a_hosted_domain_prefix_with_a_reserved_word_is_refused" {
  command = plan

  variables {
    cognito_domain_prefix = "my-cognito-app"
  }

  expect_failures = [var.cognito_domain_prefix]
}

run "a_plain_http_callback_is_refused_except_on_localhost" {
  command = plan

  variables {
    cognito_callback_urls = ["http://app.example.com/callback"]
  }

  expect_failures = [var.cognito_callback_urls]
}
