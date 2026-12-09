# LIFESPAN: permanent
"""Reads the offline plan as JSON and requires the Cognito sign-in resources to be in it.

    terraform plan -input=false -var-file=plan.tfvars.example -out=plan.tfplan
    terraform show -json plan.tfplan > plan.json
    python tests/check_plan_cognito.py plan.json

`terraform validate` accepts a stack with no Cognito at all, and the plan only fails on what is written, so a deleted `cognito.tf` would pass both. This
step names what must be planned for creation: one user pool, one app client with no secret, one hosted domain and the admin and member groups.
"""
import json
import sys


def main(path):
    with open(path, encoding="utf-8") as fh:
        plan = json.load(fh)
    created = {}
    for rc in plan.get("resource_changes", []):
        if "create" in rc["change"]["actions"]:
            created.setdefault(rc["type"], []).append(rc)
    problems = []
    for rtype in ("aws_cognito_user_pool", "aws_cognito_user_pool_client", "aws_cognito_user_pool_domain"):
        if len(created.get(rtype, [])) != 1:
            problems.append("expected one %s to be created, the plan has %d" % (rtype, len(created.get(rtype, []))))
    groups = sorted(rc["change"]["after"]["name"] for rc in created.get("aws_cognito_user_group", []))
    if groups != ["admin", "member"]:
        problems.append("expected the groups admin and member, the plan has %s" % groups)
    for rc in created.get("aws_cognito_user_pool_client", []):
        after = rc["change"]["after"]
        if after.get("generate_secret") is not False:
            problems.append("the app client must have no secret")
        if after.get("allowed_oauth_flows") != ["code"]:
            problems.append("the app client must use the authorization code flow only, it has %s" % after.get("allowed_oauth_flows"))
    for p in problems:
        print("FAIL " + p)
    print("PLAN " + ("FAIL" if problems else "PASS (user pool, public code flow client, hosted domain and two groups are planned)"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]) if len(sys.argv) == 2 else 2)
