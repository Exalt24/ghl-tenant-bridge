# Sign-in for the people who use the relay's own routes (the admin routes, /me and the per tenant summary). The machine routes keep their bearer tokens:
# HighLevel cannot sign in through a browser, so /ingest, the workflow hook and the webhooks never see a Cognito token.
#
# The relay checks the token itself (relay/relay/cognito.py): it fetches this pool's public keys and verifies the signature, issuer, token use,
# app client and expiry. No load balancer rule is involved, so the check is the same in a test and on a task. The pool id and the app client id
# reach the web task as plain environment values, because neither is a secret: the keys are public and the client has no secret.

resource "aws_cognito_user_pool" "relay" {
  name                = "${var.name}-users"
  deletion_protection = var.deletion_protection ? "ACTIVE" : "INACTIVE"

  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  mfa_configuration        = "OPTIONAL"

  software_token_mfa_configuration {
    enabled = true
  }

  password_policy {
    minimum_length                   = 12
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 7
  }

  # An operator invites each person. Nobody signs themselves up for a pool that reaches the admin routes.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }

  # The tenant a member belongs to. It is read by the relay from the ID token as `custom:tenant`.
  schema {
    name                     = "tenant"
    attribute_data_type      = "String"
    mutable                  = true
    developer_only_attribute = false
    required                 = false

    string_attribute_constraints {
      min_length = 1
      max_length = 64
    }
  }
}

# The hosted sign-in page lives at https://<prefix>.auth.<region>.amazoncognito.com.
resource "aws_cognito_user_pool_domain" "relay" {
  domain       = var.cognito_domain_prefix
  user_pool_id = aws_cognito_user_pool.relay.id
}

# The browser app's client: no client secret (a secret in a single page app is not secret), the authorization code flow, and no password flow. A public
# client sends a PKCE code challenge with the authorize request and the verifier with the token request. `write_attributes` leaves out custom:tenant,
# so a person cannot move themselves to another tenant; only an operator sets it.
resource "aws_cognito_user_pool_client" "spa" {
  name         = "${var.name}-spa"
  user_pool_id = aws_cognito_user_pool.relay.id

  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email", "profile"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = var.cognito_callback_urls
  logout_urls                          = var.cognito_logout_urls
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]

  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 30

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }

  read_attributes  = ["email", "email_verified", "custom:tenant"]
  write_attributes = ["email"]
}

# The two roles. The relay maps these group names to its roles (relay/relay/cognito.py GROUP_ROLES): admin opens the admin routes and any tenant, member
# reads only the tenant on their own ID token. The names must match, and tests/check_wiring.py fails when they stop matching.
resource "aws_cognito_user_group" "admin" {
  name         = "admin"
  user_pool_id = aws_cognito_user_pool.relay.id
  description  = "Operators: the admin routes and every tenant."
  precedence   = 1
}

resource "aws_cognito_user_group" "member" {
  name         = "member"
  user_pool_id = aws_cognito_user_pool.relay.id
  description  = "Tenant members: read their own tenant only."
  precedence   = 2
}

locals {
  # Only the web service answers people, so only its task gets these.
  cognito_environment = [
    { name = "RELAY_AUTH_COGNITO", value = "1" },
    { name = "RELAY_COGNITO_USER_POOL_ID", value = aws_cognito_user_pool.relay.id },
    { name = "RELAY_COGNITO_APP_CLIENT_ID", value = aws_cognito_user_pool_client.spa.id },
  ]
}
