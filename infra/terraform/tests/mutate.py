# LIFESPAN: permanent
"""Mutation check for the Terraform guards (the same idea as relay/tests/mutants.py).

Copies the stack to a temp folder, breaks ONE guard per mutant and runs `terraform test`. Every mutant must make the run named for it fail (other runs may fail too),
or, for ordering that the mocked provider cannot see, make tests/check_dependencies.py exit non-zero.
A mutant that survives means the test for that guard cannot fail. The unmutated copy must pass first, so a broken harness cannot pass for a caught mutant.

    python tests/mutate.py            run every mutant (about a minute after the provider is cached)
    python tests/mutate.py <text>     run only the mutants whose name contains the text
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
STACK = os.path.dirname(HERE)

# (name, file, old text, new text, the run that must fail)
MUTANTS = [
    ("database unencrypted", "data.tf", "storage_encrypted = true", "storage_encrypted = false", "database_is_private_encrypted_and_kept"),
    ("database public", "data.tf", "publicly_accessible    = false", "publicly_accessible    = true", "database_is_private_encrypted_and_kept"),
    ("database deletable", "data.tf", "deletion_protection       = var.deletion_protection", "deletion_protection       = false", "database_is_private_encrypted_and_kept"),
    ("no final snapshot", "data.tf", "skip_final_snapshot       = false", "skip_final_snapshot       = true", "database_is_private_encrypted_and_kept"),
    ("backups dropped", "data.tf", "backup_retention_period   = 7", "backup_retention_period   = 1", "database_is_private_encrypted_and_kept"),
    ("database open to the internet", "network.tf", "  to_port                      = 5432\n  referenced_security_group_id = aws_security_group.tasks.id\n}\n", "  to_port                      = 5432\n  cidr_ipv4                    = \"0.0.0.0/0\"\n}\n", "database_accepts_only_the_task_group"),
    ("database on the wrong port", "network.tf", "  description                  = \"Postgres, from the relay tasks only\"\n  ip_protocol                  = \"tcp\"\n  from_port                    = 5432", "  description                  = \"Postgres, from the relay tasks only\"\n  ip_protocol                  = \"tcp\"\n  from_port                    = 5433", "database_accepts_only_the_task_group"),
    ("web task gets a public ip", "ecs.tf", "    assign_public_ip = false\n  }\n\n  load_balancer", "    assign_public_ip = true\n  }\n\n  load_balancer", "tasks_are_private_and_only_the_balancer_reaches_them"),
    ("tasks open to the internet", "network.tf", "  to_port                      = 8000\n  referenced_security_group_id = aws_security_group.alb.id\n}\n\n# The vendors", "  to_port                      = 8000\n  cidr_ipv4                    = \"0.0.0.0/0\"\n}\n\n# The vendors", "tasks_are_private_and_only_the_balancer_reaches_them"),
    ("a secret in the plain environment", "ecs.tf", "    { name = \"RELAY_ENV\", value = \"prod\" },", "    { name = \"RELAY_ENV\", value = \"prod\" },\n    { name = \"RELAY_ADMIN_TOKEN\", value = \"literal\" },", "no_secret_is_a_plain_environment_value"),
    ("the worker also gets the admin token", "ecs.tf", "  secrets_worker = concat([\n", "  secrets_worker = concat([\n    { name = \"RELAY_ADMIN_TOKEN\", valueFrom = aws_secretsmanager_secret.admin_token.arn },\n", "the_worker_holds_only_the_secrets_it_uses"),
    ("the worker runs under the web role", "ecs.tf", "  execution_role_arn       = aws_iam_role.execution_worker.arn", "  execution_role_arn       = aws_iam_role.execution_web.arn", "the_worker_holds_only_the_secrets_it_uses"),
    ("database password stored as a plain argument", "data.tf", "  password_wo         = ephemeral.random_password.db.result\n  password_wo_version = var.secrets_version", "  password = \"hunter2hunter2\"", "passwords_are_write_only_and_never_in_state"),
    ("a token stored as a plain secret string", "data.tf", "  secret_id                = aws_secretsmanager_secret.ingest_token.id\n  secret_string_wo         = ephemeral.random_password.ingest_token.result\n  secret_string_wo_version = var.secrets_version", "  secret_id     = aws_secretsmanager_secret.ingest_token.id\n  secret_string = \"literal-token\"", "passwords_are_write_only_and_never_in_state"),
    ("worker starts the web server", "ecs.tf", "command                = [\"python\", \"-m\", \"relay.worker\"]", "command                = [\"python\", \"-m\", \"relay.app\"]", "worker_runs_the_worker_and_the_filesystem_is_read_only"),
    ("writable root filesystem", "ecs.tf", "      name                   = \"web\"\n      image                  = local.image\n      essential              = true\n      readonlyRootFilesystem = true", "      name                   = \"web\"\n      image                  = local.image\n      essential              = true\n      readonlyRootFilesystem = false", "worker_runs_the_worker_and_the_filesystem_is_read_only"),
    ("task runs as root", "ecs.tf", "      user                   = \"10001\"\n      command", "      user                   = \"0\"\n      command", "worker_runs_the_worker_and_the_filesystem_is_read_only"),
    ("no writable tmp for the web task", "ecs.tf", "      secrets                = local.secrets_web\n      mountPoints            = local.mount_points\n", "      secrets                = local.secrets_web\n", "tmp_is_a_writable_volume_under_a_read_only_root"),
    ("HOME not pointed at the volume", "ecs.tf", "    { name = \"HOME\", value = \"/tmp\" },\n", "", "tmp_is_a_writable_volume_under_a_read_only_root"),
    ("the load balancer checks the database again", "alb.tf", "    path                = \"/livez\"", "    path                = \"/health\"", "health_checks_do_not_depend_on_the_database"),
    ("no https listener with a certificate", "alb.tf", "count = var.certificate_arn == \"\" ? 0 : 1", "count = 0", "with_a_certificate_port_80_only_redirects"),
    ("port 80 forwards even with a certificate", "alb.tf", "type             = var.certificate_arn == \"\" ? \"forward\" : \"redirect\"", "type             = \"forward\"", "with_a_certificate_port_80_only_redirects"),
    ("https listener without a certificate", "alb.tf", "count = var.certificate_arn == \"\" ? 0 : 1", "count = 1", "without_a_certificate_there_is_no_https_listener"),
    ("plain http accepted by default", "alb.tf", "condition     = var.certificate_arn != \"\" || var.allow_plain_http", "condition     = var.certificate_arn != \"\" || true", "plain_http_is_refused_unless_asked_for"),
    ("image lifecycle policy changed", "ecs.tf", "countType   = \"imageCountMoreThan\"", "countType   = \"sinceImagePushed\"", "images_expire_and_the_web_tier_scales"),
    ("autoscaling floor of one task", "variables.tf", "  description = \"Autoscaling floor for the web service.\"\n  type        = number\n  default     = 2", "  description = \"Autoscaling floor for the web service.\"\n  type        = number\n  default     = 1", "images_expire_and_the_web_tier_scales"),
    ("the worker no longer gets the vendor secrets", "ecs.tf", "    { name = \"RELAY_CONFIG\", valueFrom = aws_secretsmanager_secret.relay_config.arn },\n  ], local.vendor_secrets)\n\n  # HOME=/tmp", "    { name = \"RELAY_CONFIG\", valueFrom = aws_secretsmanager_secret.relay_config.arn },\n  ], [])\n\n  # HOME=/tmp", "vendor_secrets_reach_both_services"),
    ("a dns name without a zone is accepted", "variables.tf", "condition     = (var.domain_name == \"\") == (var.route53_zone_id == \"\")", "condition     = (var.domain_name == \"\") == (var.route53_zone_id == \"\") || true", "a_dns_name_without_a_zone_is_refused"),
    ("the web service stops waiting for the secret values", "ecs.tf", "    aws_secretsmanager_secret_version.admin_token,\n    aws_secretsmanager_secret_version.relay_config,\n  ]\n\n  lifecycle", "    aws_secretsmanager_secret_version.relay_config,\n  ]\n\n  lifecycle", "script:check_dependencies.py"),
    ("the worker stops waiting for the database", "ecs.tf", "    aws_db_instance.relay,\n    aws_secretsmanager_secret_version.database_url,\n    aws_secretsmanager_secret_version.relay_config,\n  ]\n}", "    aws_secretsmanager_secret_version.database_url,\n    aws_secretsmanager_secret_version.relay_config,\n  ]\n}", "script:check_dependencies.py"),
    ("the web service stops waiting for the https listener", "ecs.tf", "    aws_lb_listener.http,\n    aws_lb_listener.https,\n", "    aws_lb_listener.http,\n", "script:check_dependencies.py"),
    ("the worker no longer waits for a healthy first start", "ecs.tf", "  desired_count                      = 1\n  launch_type                        = \"FARGATE\"\n  wait_for_steady_state              = true\n", "  desired_count                      = 1\n  launch_type                        = \"FARGATE\"\n  wait_for_steady_state              = false\n", "services_wait_for_a_healthy_first_start"),
    ("a vendor secret arn with a json key is accepted", "variables.tf", "alltrue([for arn in values(var.vendor_secret_arns) : can(", "alltrue([for arn in values(var.vendor_secret_arns) : true || can(", "a_vendor_secret_arn_with_a_json_key_is_refused"),
    ("a web ceiling below the floor is accepted", "variables.tf", "condition     = var.web_max_count >= var.web_min_count", "condition     = var.web_max_count >= 0 && var.web_min_count >= 0", "a_web_ceiling_below_the_floor_is_refused"),
    ("the worker policy can read the admin token", "ecs.tf", "      aws_secretsmanager_secret.database_url.arn,\n      aws_secretsmanager_secret.relay_config.arn,\n    ], values(var.vendor_secret_arns))", "      aws_secretsmanager_secret.database_url.arn,\n      aws_secretsmanager_secret.admin_token.arn,\n      aws_secretsmanager_secret.relay_config.arn,\n    ], values(var.vendor_secret_arns))", "each_role_can_read_only_its_own_secrets"),
    ("the ingest token entry points at the admin secret", "ecs.tf", "{ name = \"RELAY_INGEST_TOKEN\", valueFrom = aws_secretsmanager_secret.ingest_token.arn }", "{ name = \"RELAY_INGEST_TOKEN\", valueFrom = aws_secretsmanager_secret.admin_token.arn }", "every_secret_entry_points_at_its_own_secret"),
    ("the worker policy is attached to the web role", "ecs.tf", "  role        = aws_iam_role.execution_worker.id\n  policy      = data.aws_iam_policy_document.read_secrets_worker.json", "  role        = aws_iam_role.execution_web.id\n  policy      = data.aws_iam_policy_document.read_secrets_worker.json", "each_role_can_read_only_its_own_secrets"),
    ("the load balancer can be deleted", "alb.tf", "enable_deletion_protection = var.deletion_protection", "enable_deletion_protection = false", "the_load_balancer_is_protected_from_deletion"),
    ("relay_live accepts anything", "variables.tf", "condition     = contains([\"0\", \"1\"], var.relay_live)", "condition     = contains([\"0\", \"1\", var.relay_live], var.relay_live)", "relay_live_must_be_zero_or_one"),
    ("the worker service runs the web task definition", "ecs.tf", "task_definition                    = aws_ecs_task_definition.worker.arn", "task_definition                    = aws_ecs_task_definition.web.arn", "each_service_runs_its_own_task_definition"),
    ("the ingest token entry points at the admin secret (source check)", "ecs.tf", "{ name = \"RELAY_INGEST_TOKEN\", valueFrom = aws_secretsmanager_secret.ingest_token.arn }", "{ name = \"RELAY_INGEST_TOKEN\", valueFrom = aws_secretsmanager_secret.admin_token.arn }", "script:check_wiring.py"),
    ("the worker policy lists the admin token (source check)", "ecs.tf", "      aws_secretsmanager_secret.database_url.arn,\n      aws_secretsmanager_secret.relay_config.arn,\n    ], values(var.vendor_secret_arns))", "      aws_secretsmanager_secret.database_url.arn,\n      aws_secretsmanager_secret.admin_token.arn,\n      aws_secretsmanager_secret.relay_config.arn,\n    ], values(var.vendor_secret_arns))", "script:check_wiring.py"),
    ("the tmp mount is read only", "ecs.tf", "mount_points = [{ sourceVolume = \"tmp\", containerPath = \"/tmp\", readOnly = false }]", "mount_points = [{ sourceVolume = \"tmp\", containerPath = \"/tmp\", readOnly = true }]", "tmp_is_a_writable_volume_under_a_read_only_root"),
    ("the https listener uses an old tls policy", "alb.tf", "ELBSecurityPolicy-TLS13-1-2-2021-06", "ELBSecurityPolicy-2016-08", "with_a_certificate_port_80_only_redirects"),
    ("the health matcher accepts a 404", "alb.tf", "matcher             = \"200\"", "matcher             = \"200-499\"", "health_checks_do_not_depend_on_the_database"),
    ("an empty image tag is accepted", "variables.tf", "condition     = length(var.image_tag) > 0", "condition     = length(var.image_tag) >= 0", "an_empty_image_tag_is_refused"),
    ("a desired count outside the bounds is accepted", "variables.tf", "condition     = var.web_desired_count >= var.web_min_count && var.web_desired_count <= var.web_max_count", "condition     = var.web_desired_count >= 0", "a_desired_count_outside_the_scaling_bounds_is_refused"),
    ("a zero task floor is accepted", "variables.tf", "condition     = var.web_min_count >= 1", "condition     = var.web_min_count >= 0", "a_zero_task_floor_is_refused"),
    ("one subnet accepted", "variables.tf", "condition     = length(var.public_subnet_ids) >= 2", "condition     = length(var.public_subnet_ids) >= 1", "subnets_in_two_zones_are_required"),
    ('cognito client gets a secret', 'cognito.tf', 'generate_secret                      = false', 'generate_secret                      = true', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('cognito client allows the implicit flow', 'cognito.tf', 'allowed_oauth_flows                  = ["code"]', 'allowed_oauth_flows                  = ["code", "implicit"]', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('cognito client allows a password flow', 'cognito.tf', 'explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]', 'explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH", "ALLOW_USER_PASSWORD_AUTH"]', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('cognito client may write the tenant', 'cognito.tf', 'write_attributes = ["email"]', 'write_attributes = ["email", "custom:tenant"]', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('cognito client cannot read the tenant', 'cognito.tf', 'read_attributes  = ["email", "email_verified", "custom:tenant"]', 'read_attributes  = ["email", "email_verified"]', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('cognito pool allows self sign-up', 'cognito.tf', 'allow_admin_create_user_only = true', 'allow_admin_create_user_only = false', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('cognito admin group no longer outranks member', 'cognito.tf', 'precedence   = 1', 'precedence   = 3', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('cognito hosted domain is not the variable', 'cognito.tf', 'domain       = var.cognito_domain_prefix', 'domain       = "a-fixed-prefix"', 'cognito_sign_in_is_a_public_code_flow_client_with_two_groups_and_a_hosted_domain'),
    ('the web task loses the pool id', 'cognito.tf', '    { name = "RELAY_COGNITO_USER_POOL_ID", value = aws_cognito_user_pool.relay.id },\n', '', 'the_web_task_gets_the_pool_and_client_ids_and_the_worker_gets_nothing_of_cognito'),
    ('the web task gets the pool id as the client id', 'cognito.tf', 'value = aws_cognito_user_pool_client.spa.id }', 'value = aws_cognito_user_pool.relay.id }', 'the_web_task_gets_the_pool_and_client_ids_and_the_worker_gets_nothing_of_cognito'),
    ('the worker task gets the Cognito settings', 'ecs.tf', '      environment            = local.environment\n      secrets                = local.secrets_worker', '      environment            = concat(local.environment, local.cognito_environment)\n      secrets                = local.secrets_worker', 'the_web_task_gets_the_pool_and_client_ids_and_the_worker_gets_nothing_of_cognito'),
    ('the web task no longer gets the Cognito settings', 'ecs.tf', 'environment            = concat(local.environment, local.cognito_environment)', 'environment            = local.environment', 'the_web_task_gets_the_pool_and_client_ids_and_the_worker_gets_nothing_of_cognito'),
    ('the emulator key address is set on the web task', 'cognito.tf', '    { name = "RELAY_AUTH_COGNITO", value = "1" },\n', '    { name = "RELAY_AUTH_COGNITO", value = "1" },\n    { name = "RELAY_COGNITO_JWKS_URL", value = "http://127.0.0.1:5000" },\n', 'the_web_task_gets_the_pool_and_client_ids_and_the_worker_gets_nothing_of_cognito'),
    ('a hosted domain prefix with a reserved word is accepted', 'variables.tf', ' && !can(regex("aws|amazon|cognito", var.cognito_domain_prefix))', '', 'a_hosted_domain_prefix_with_a_reserved_word_is_refused'),
    ('a plain http callback is accepted', 'variables.tf', 'length(var.cognito_callback_urls) > 0 && alltrue([for u in var.cognito_callback_urls : can(regex("^(https://|http://localhost[:/])", u))])', 'length(var.cognito_callback_urls) > 0', 'a_plain_http_callback_is_refused_except_on_localhost'),
    ('the member group is renamed (source check)', 'cognito.tf', '  name         = "member"', '  name         = "members"', 'script:check_wiring.py'),
    ('the switch variable is renamed (source check)', 'cognito.tf', '{ name = "RELAY_AUTH_COGNITO", value = "1" }', '{ name = "RELAY_AUTH_COGNITO_ON", value = "1" }', 'script:check_wiring.py'),
    ('the emulator key address is set on the web task (source check)', 'cognito.tf', '    { name = "RELAY_AUTH_COGNITO", value = "1" },\n', '    { name = "RELAY_AUTH_COGNITO", value = "1" },\n    { name = "RELAY_COGNITO_JWKS_URL", value = "http://127.0.0.1:5000" },\n', 'script:check_wiring.py'),
    ('the worker task gets the Cognito settings (source check)', 'ecs.tf', '      environment            = local.environment\n      secrets                = local.secrets_worker', '      environment            = concat(local.environment, local.cognito_environment)\n      secrets                = local.secrets_worker', 'script:check_wiring.py'),
]


def tf(args, cwd, env):
    return subprocess.run(["terraform"] + args, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)


def main():
    work = tempfile.mkdtemp(prefix="tfmut_")
    cache = os.path.join(tempfile.gettempdir(), "tf_plugin_cache")
    os.makedirs(cache, exist_ok=True)
    # The stack is copied to a temp folder, so the source check that reads the relay's Cognito names is told where the real relay is.
    os.environ.setdefault("RELAY_SRC", os.path.join(os.path.dirname(os.path.dirname(STACK)), "relay", "relay"))
    env = dict(os.environ, TF_PLUGIN_CACHE_DIR=cache, TF_IN_AUTOMATION="1", NO_COLOR="1")
    failures = []
    try:
        def fresh():
            # A new folder each time: on Windows a finished terraform process can hold files for a moment, so reusing one path races its own cleanup.
            dst = os.path.join(tempfile.mkdtemp(prefix="stack_", dir=work), "stack")
            shutil.copytree(STACK, dst, ignore=shutil.ignore_patterns(".terraform", "*.tfstate*"))
            return dst

        base = fresh()
        init = tf(["init", "-backend=false", "-input=false"], base, env)
        if init.returncode != 0:
            print("FAIL: init\n" + init.stdout[-600:] + init.stderr[-600:])
            return 1
        ok = tf(["test", "-no-color"], base, env)
        if ok.returncode != 0:
            print("FAIL: the unmutated stack does not pass its own tests\n" + ok.stdout[-1200:])
            return 1
        for script in ("check_dependencies.py", "check_wiring.py"):
            dep = subprocess.run([sys.executable, "-I", os.path.join(base, "tests", script)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            if dep.returncode != 0:
                print("FAIL: the unmutated stack does not pass " + script + "\n" + dep.stdout[-600:])
                return 1
        print("baseline: pass")
        only = [a for a in sys.argv[1:] if not a.startswith('-')]
        todo = [m for m in MUTANTS if not only or any(o in m[0] for o in only)]
        for name, fname, old, new, run in todo:
            dst = fresh()
            path = os.path.join(dst, fname)
            with open(path, encoding="utf-8", newline="") as fh:
                text = fh.read().replace("\r\n", "\n")
            if text.count(old) != 1:
                failures.append("%s: the text to break matched %d times, not 1 (the stack changed under the mutant)" % (name, text.count(old)))
                continue
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text.replace(old, new))
            if run.startswith("script:"):
                # A source-level check (ordering the mocked provider cannot see): the script itself must exit non-zero on the broken copy.
                script = run.split(":", 1)[1]
                res = subprocess.run([sys.executable, "-I", os.path.join(dst, "tests", script)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                caught = res.returncode != 0
                print("%-45s %s" % (name, "caught by " + script if caught else "SURVIVED"))
                if not caught:
                    failures.append("%s: not caught by %s" % (name, script))
                continue
            # A mutant that survives is run once more before it is called a survivor: a real survivor stays green on the second run too, and a transient
            # failure of init or of the provider cache on a shared runner (seen once in CI on 2026-12-09, in a mutant that is caught on every other run) does not.
            for attempt in (1, 2):
                tf(["init", "-backend=false", "-input=false"], dst, env)
                res = tf(["test", "-no-color"], dst, env)
                out = res.stdout + res.stderr
                caught = res.returncode != 0 and ('run "%s"... fail' % run) in out
                if caught:
                    break
                if attempt == 1:
                    print("%-45s not caught on the first run, running it once more (exit %d, last lines: %s)" % (name, res.returncode, " / ".join(out.strip().splitlines()[-3:])[:300]))
            print("%-45s %s" % (name, "caught by " + run if caught else "SURVIVED"))
            if not caught:
                failures.append("%s: not caught by %s" % (name, run))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("MUTANTS: %d of %d caught" % (len(todo) - len(failures), len(todo)))
    for f in failures:
        print("  " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
