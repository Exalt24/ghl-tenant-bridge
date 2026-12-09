"""A local Cognito compatible issuer: the moto server, run in Docker, driven through its Cognito user pool API over plain HTTP.

The container is moto's own `motoserver/moto` image pinned to a version. moto's cognito-idp service creates user pools, app clients, groups and users,
signs a user in (`InitiateAuth`) and issues RS256 access and ID tokens in Cognito's shape (issuer `https://cognito-idp.<region>.amazonaws.com/<pool id>`,
`token_use`, `client_id` or `aud`, `cognito:groups`, `custom:` attributes), and serves the pool's keys at `/<pool id>/.well-known/jwks.json`.
What it does not do: the hosted UI, the authorization code and PKCE exchange, or the token endpoint at `<domain>.auth.<region>.amazoncognito.com`.

Started on a random localhost port and always removed with `docker rm -f` when the run ends (also at interpreter exit, if a test run is killed politely).
"""

from __future__ import annotations

import atexit
import subprocess
import time
import uuid
from typing import Any

import httpx

IMAGE = "motoserver/moto:5.2.7"
REGION = "us-east-1"
TARGET = "AWSCognitoIdentityProviderService."
SIGV4 = f"AWS4-HMAC-SHA256 Credential=testing/20260101/{REGION}/cognito-idp/aws4_request, SignedHeaders=host, Signature=0"


def docker_available() -> bool:
    try:
        return subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class CognitoEmulator:
    def __init__(self) -> None:
        self.name = "relay-cognito-" + uuid.uuid4().hex[:10]
        self.base = ""
        self._http = httpx.Client(timeout=10.0, trust_env=False)
        self._started = False

    def start(self) -> "CognitoEmulator":
        out = subprocess.run(
            ["docker", "run", "-d", "--name", self.name, "-p", "127.0.0.1::5000", IMAGE], capture_output=True, text=True, encoding="utf-8", timeout=300
        )
        if out.returncode != 0:
            raise RuntimeError("could not start the emulator container: " + out.stderr.strip()[:300])
        self._started = True
        atexit.register(self.stop)
        port = subprocess.run(["docker", "port", self.name, "5000/tcp"], capture_output=True, text=True, encoding="utf-8", timeout=30).stdout.strip().splitlines()[0].rsplit(":", 1)[1]
        self.base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                if self._http.get(self.base + "/moto-api/").status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        raise RuntimeError("the emulator did not answer within 60 seconds")

    def stop(self) -> None:
        if self._started:
            self._started = False
            subprocess.run(["docker", "rm", "-f", "-v", self.name], capture_output=True, timeout=60)
        self._http.close()

    # ---- the Cognito user pool API (AWS JSON 1.1) ---------------------------------------------------------------
    def call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        res = self._http.post(
            self.base + "/",
            json=body,
            headers={"X-Amz-Target": TARGET + action, "Content-Type": "application/x-amz-json-1.1", "Authorization": SIGV4},
        )
        if res.status_code != 200:
            raise RuntimeError(f"{action} answered {res.status_code}: {res.text[:300]}")
        return res.json()

    def jwks_url(self, pool_id: str) -> str:
        return f"{self.base}/{pool_id}/.well-known/jwks.json"

    def make_pool(self, *, name: str = "relay-test") -> "Pool":
        pool = self.call(
            "CreateUserPool",
            {"PoolName": name, "Schema": [{"Name": "tenant", "AttributeDataType": "String", "Mutable": True}]},
        )["UserPool"]
        pool_id = pool["Id"]
        for group in ("admin", "member"):
            self.call("CreateGroup", {"UserPoolId": pool_id, "GroupName": group})
        return Pool(self, pool_id)


class Pool:
    def __init__(self, emu: CognitoEmulator, pool_id: str) -> None:
        self.emu = emu
        self.id = pool_id

    def add_client(self, name: str = "spa") -> str:
        """A public client: no secret, as the Terraform app client is."""
        return self.emu.call(
            "CreateUserPoolClient",
            {"UserPoolId": self.id, "ClientName": name, "GenerateSecret": False, "ExplicitAuthFlows": ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]},
        )["UserPoolClient"]["ClientId"]

    def add_user(self, username: str, password: str, *, groups: tuple[str, ...] = (), tenant: str | None = None) -> None:
        attrs = [{"Name": "email", "Value": f"{username}@example.com"}]
        if tenant:
            attrs.append({"Name": "custom:tenant", "Value": tenant})
        self.emu.call("AdminCreateUser", {"UserPoolId": self.id, "Username": username, "UserAttributes": attrs, "MessageAction": "SUPPRESS"})
        self.emu.call("AdminSetUserPassword", {"UserPoolId": self.id, "Username": username, "Password": password, "Permanent": True})
        for g in groups:
            self.emu.call("AdminAddUserToGroup", {"UserPoolId": self.id, "Username": username, "GroupName": g})

    def sign_in(self, client_id: str, username: str, password: str) -> dict[str, str]:
        """The tokens the emulator issues for a password sign in: AccessToken, IdToken, RefreshToken."""
        res = self.emu.call(
            "InitiateAuth",
            {"AuthFlow": "USER_PASSWORD_AUTH", "ClientId": client_id, "AuthParameters": {"USERNAME": username, "PASSWORD": password}},
        )
        return res["AuthenticationResult"]
