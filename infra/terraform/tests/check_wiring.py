# LIFESPAN: permanent
"""Source check for the secret wiring that the mocked provider cannot tell apart on its own.

    python tests/check_wiring.py        exit 0 when every secret name points at the secret of that name in every place it appears

A task definition names a Secrets Manager entry by ARN, and an IAM policy lists the ARNs a role may read. A swap (the ingest token's entry pointing at the admin
secret, the worker policy listing a token it does not use) is valid Terraform and applies cleanly, so this reads ecs.tf and checks the whole table of
(service x secret name) instead of the few cases that happened to be found.

The Cognito names are checked the same way, against the relay's own source (relay/relay/cognito.py and config.py): the Cognito group names Terraform creates
must be exactly the group names the relay maps to roles, and the environment variables the web task receives must be exactly the ones the relay reads
to turn sign-in on (the switch, the pool id and the app client id), never the emulator key address, and never in the worker task. A renamed group or variable
is valid Terraform and a valid relay, and every sign-in would answer 403 or the setting would be silently ignored.
"""
import itertools
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STACK = os.path.dirname(HERE)

OWN = {  # environment variable name -> the resource that must back it
    "DATABASE_URL": "database_url",
    "RELAY_INGEST_TOKEN": "ingest_token",
    "RELAY_ADMIN_TOKEN": "admin_token",
    "RELAY_CONFIG": "relay_config",
}
SERVICES = {  # service -> (locals list name, policy document name, secrets it may hold)
    "web": ("secrets_web", "read_secrets_web", ["DATABASE_URL", "RELAY_INGEST_TOKEN", "RELAY_ADMIN_TOKEN", "RELAY_CONFIG"]),
    "worker": ("secrets_worker", "read_secrets_worker", ["DATABASE_URL", "RELAY_CONFIG"]),
}


def block(text, start_pattern, length=2500):
    m = re.search(start_pattern, text)
    return text[m.start(): m.start() + length] if m else ""


RELAY_SRC = os.environ.get("RELAY_SRC") or os.path.join(STACK, "..", "..", "relay", "relay")
COGNITO_NEEDED = {"RELAY_AUTH_COGNITO", "RELAY_COGNITO_USER_POOL_ID", "RELAY_COGNITO_APP_CLIENT_ID"}


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def cognito_problems(ecs_text):
    problems = []
    try:
        relay_cognito = read(os.path.join(RELAY_SRC, "cognito.py"))
        relay_config = read(os.path.join(RELAY_SRC, "config.py"))
    except OSError:
        return ["the relay source is not at %s (set RELAY_SRC): the Cognito names cannot be checked" % RELAY_SRC]
    tf_text = read(os.path.join(STACK, "cognito.tf"))
    mapping = re.search(r"GROUP_ROLES\s*=\s*\{([^}]*)\}", relay_cognito)
    relay_groups = set(re.findall(r'"([^"]+)"\s*:', mapping.group(1))) if mapping else set()
    tf_groups = set(re.findall(r'resource "aws_cognito_user_group" "\w+" \{\s*name\s*=\s*"([^"]+)"', tf_text))
    if not relay_groups:
        problems.append("cognito: GROUP_ROLES was not found in relay/cognito.py")
    if relay_groups != tf_groups:
        problems.append("cognito: Terraform creates the groups %s and the relay maps %s" % (sorted(tf_groups), sorted(relay_groups)))
    read_by_relay = set(re.findall(r'env\.get\("(RELAY_(?:AUTH_)?COGNITO[A-Z_]*)"', relay_config))
    block = re.search(r"cognito_environment\s*=\s*\[(.*?)\n  \]", tf_text, re.S)
    set_by_tf = set(re.findall(r'name\s*=\s*"(RELAY_[A-Z_]*COGNITO[A-Z_]*)"', block.group(1))) if block else set()
    if set_by_tf != COGNITO_NEEDED:
        problems.append("cognito: the web task is given %s, the relay needs %s" % (sorted(set_by_tf), sorted(COGNITO_NEEDED)))
    if not COGNITO_NEEDED <= read_by_relay:
        problems.append("cognito: the relay no longer reads %s" % sorted(COGNITO_NEEDED - read_by_relay))
    if "RELAY_COGNITO_JWKS_URL" in set_by_tf:
        problems.append("cognito: the emulator key address must never be set in Terraform")
    web = block_of(ecs_text, r'resource "aws_ecs_task_definition" "web"', 3500)
    worker = block_of(ecs_text, r'resource "aws_ecs_task_definition" "worker"', 3500)
    if "local.cognito_environment" not in web:
        problems.append("cognito: the web task definition does not receive local.cognito_environment")
    if "cognito" in worker:
        problems.append("cognito: the worker task definition must not receive the Cognito settings")
    return problems


def block_of(text, start_pattern, length):
    m = re.search(start_pattern, text)
    return text[m.start(): m.start() + length] if m else ""


def main():
    with open(os.path.join(STACK, "ecs.tf"), encoding="utf-8") as fh:
        text = fh.read()
    problems = []
    # CLASS-TABLE: every (service x environment variable) pair, the vocabulary being the four secrets and the two services
    for service, name in itertools.product(SERVICES, OWN):
        locals_name, policy_name, allowed = SERVICES[service]
        in_list = block(text, r"%s\s*=\s*concat\(\[" % locals_name, 900).split("], local.vendor_secrets)")[0]
        entry = re.search(r'\{\s*name\s*=\s*"%s"\s*,\s*valueFrom\s*=\s*aws_secretsmanager_secret\.(\w+)\.arn\s*\}' % name, in_list)
        policy = block(text, r'data "aws_iam_policy_document" "%s"' % policy_name, 700)
        in_policy = ("aws_secretsmanager_secret.%s.arn" % OWN[name]) in policy
        if name in allowed:
            if not entry:
                problems.append("%s: %s is missing from %s" % (service, name, locals_name))
            elif entry.group(1) != OWN[name]:
                problems.append("%s: %s points at aws_secretsmanager_secret.%s, not .%s" % (service, name, entry.group(1), OWN[name]))
            if not in_policy:
                problems.append("%s: the %s policy does not list the %s secret it injects" % (service, policy_name, OWN[name]))
        else:
            if entry:
                problems.append("%s: %s must not be injected into the %s task" % (service, name, service))
            if in_policy:
                problems.append("%s: the %s policy must not list the %s secret" % (service, policy_name, OWN[name]))
    problems += cognito_problems(text)
    for p in problems:
        print("FAIL " + p)
    print("WIRING " + ("FAIL" if problems else "PASS (%d service x secret pairs checked, and the Cognito group and variable names)" % (len(SERVICES) * len(OWN))))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
