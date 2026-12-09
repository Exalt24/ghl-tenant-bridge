"""Amazon Cognito sign-in: the token check (relay/cognito.py), its configuration and the routes that accept it.

Two issuers run the same route tests. `local` mints tokens with a key made in the test and serves its keys from an injected fake, so it needs no Docker.
`emulator` is the moto server in Docker (tests/fakes/cognito_emulator.py): a user pool, an app client, two groups and four users are created through its
Cognito API, each user signs in, and the relay is called with the tokens the emulator issued and its keys fetched over HTTP. With Docker missing the
emulator half is skipped and says so; RELAY_REQUIRE_COGNITO_EMULATOR=1 (set in CI) turns that skip into a failure.

Every refusal test has a positive control: the same request with the untouched token must answer 200 first, so a broken request cannot pass for a refusal.
"""

from __future__ import annotations

import base64
import json
import os
import random
import time
from functools import cache

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from relay.app import Deps, create_app
from relay.cognito import CognitoCfg, CognitoError, CognitoUnavailable, CognitoVerifier, issuer_for, region_of
from relay.config import ConfigError, load_config
from relay.http import Http, HttpConnectError, HttpResult

from .fakes.cognito_emulator import CognitoEmulator, docker_available
from .helpers import ADMIN_TOKEN, INGEST_TOKEN, LOCATION

REQUIRE_EMULATOR = os.environ.get("RELAY_REQUIRE_COGNITO_EMULATOR") == "1"
PASSWORD = "Passw0rd!relay"
# user -> (group or None, tenant)
USERS = {"ada": ("admin", "acme"), "bea": ("member", "acme"), "cy": ("member", "other"), "dee": (None, "acme")}


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@cache
def local_key(n: int) -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk(key: rsa.RSAPrivateKey, kid: str) -> dict:
    nums = key.public_key().public_numbers()
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid, "n": b64(nums.n.to_bytes(256, "big")), "e": b64(nums.e.to_bytes(3, "big"))}


def mint(key: rsa.RSAPrivateKey, kid: str, claims: dict, alg: str = "RS256") -> str:
    signing_input = b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode()) + "." + b64(json.dumps(claims).encode())
    sig = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return signing_input + "." + b64(sig)


def claims_for(pool_id: str, client: str, use: str, *, now: float | None = None, group: str | None = None, tenant: str | None = None, **over) -> dict:
    now = int(now if now is not None else time.time())
    c = {"iss": issuer_for(pool_id), "sub": "sub-" + pool_id[-4:], "token_use": use, "iat": now, "exp": now + 3600, "jti": "j"}
    if use == "access":
        c.update({"client_id": client, "username": "ada", "scope": "aws.cognito.signin.user.admin"})
    else:
        c.update({"aud": client, "cognito:username": "ada"})
        if tenant:
            c["custom:tenant"] = tenant
    if group:
        c["cognito:groups"] = [group]
    c.update(over)
    return c


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeJwks:
    """The one HTTP seam, answering as a Cognito key endpoint: `published` is kid -> private key, `down` makes every call fail to connect."""

    def __init__(self, published: dict[str, rsa.RSAPrivateKey] | None = None, clock=time.time) -> None:
        self.published = dict(published or {})
        self.down = False
        self.clock = clock
        self.log: list[tuple[float, str, set[str]]] = []  # (time, outcome, kids served)

    def request(self, method, url, *, headers=None, body=None, timeout, max_text=2000):
        if self.down:
            self.log.append((self.clock(), "down", set()))
            raise HttpConnectError("ConnectError")
        kids = set(self.published)
        self.log.append((self.clock(), "ok", kids))
        return HttpResult(status=200, text=json.dumps({"keys": [jwk(k, kid) for kid, k in self.published.items()]}))


class Counting:
    """Wraps any HTTP seam and counts the requests that reached it."""

    def __init__(self, inner) -> None:
        self.inner, self.urls = inner, []

    def request(self, method, url, **kw):
        self.urls.append(url)
        return self.inner.request(method, url, **kw)


# ---- the two issuers --------------------------------------------------------------------------------------------


class LocalIssuer:
    kind = "local"
    pool_id = "us-east-1_LocalPoolA1"
    other_pool_id = "us-east-1_LocalPoolB2"
    client_id = "localclientmain"
    other_client_id = "localclientother"

    def __init__(self) -> None:
        self.key = local_key(0)

    def jwks_url(self, pool_id: str) -> str:
        return "http://127.0.0.1:9/" + pool_id + "/.well-known/jwks.json"

    def http(self):
        return Counting(FakeJwks({"local-1": self.key}))

    def token(self, user: str, use: str, *, other_client: bool = False) -> str:
        group, tenant = USERS[user]
        client = self.other_client_id if other_client else self.client_id
        return mint(self.key, "local-1", claims_for(self.pool_id, client, use, group=group, tenant=tenant))


class EmulatorIssuer:
    kind = "emulator"

    def __init__(self, emu: CognitoEmulator) -> None:
        self.emu = emu
        pool = emu.make_pool()
        self.pool_id = pool.id
        self.other_pool_id = emu.make_pool(name="relay-test-b").id
        self.client_id = pool.add_client("spa")
        self.other_client_id = pool.add_client("second-app")
        for name, (group, tenant) in USERS.items():
            pool.add_user(name, PASSWORD, groups=(group,) if group else (), tenant=tenant)
        self._tokens = {
            (name, other): pool.sign_in(self.other_client_id if other else self.client_id, name, PASSWORD)
            for name in USERS
            for other in (False, True)
        }

    def jwks_url(self, pool_id: str) -> str:
        return self.emu.jwks_url(pool_id)

    def http(self):
        return Counting(Http())

    def token(self, user: str, use: str, *, other_client: bool = False) -> str:
        return self._tokens[(user, other_client)]["AccessToken" if use == "access" else "IdToken"]


@pytest.fixture(scope="module")
def emulator_issuer():
    if not docker_available():
        if REQUIRE_EMULATOR:
            pytest.fail("RELAY_REQUIRE_COGNITO_EMULATOR=1 but Docker is not available")
        pytest.skip("Docker is not available: the Cognito emulator half is not run here, CI runs it")
    emu = CognitoEmulator().start()
    try:
        yield EmulatorIssuer(emu)
    finally:
        emu.stop()


@pytest.fixture(scope="module", params=["local", "emulator"])
def issuer(request):
    if request.param == "local":
        return LocalIssuer()
    return request.getfixturevalue("emulator_issuer")


# ---- building the app -------------------------------------------------------------------------------------------


def make_env(issuer, *, pool=None, client=None, jwks_pool=None, enabled=True, admin_token=True, **extra) -> dict[str, str]:
    env = {
        "RELAY_ENV": "test",
        "RELAY_INGEST_TOKEN": INGEST_TOKEN,
        "RELAY_CONFIG": json.dumps({"locations": {LOCATION: "acme"}, "tenants": {"acme": {}, "other": {}}}),
    }
    if admin_token:
        env["RELAY_ADMIN_TOKEN"] = ADMIN_TOKEN
    if enabled:
        env.update(
            RELAY_AUTH_COGNITO="1",
            RELAY_COGNITO_USER_POOL_ID=pool or issuer.pool_id,
            RELAY_COGNITO_APP_CLIENT_ID=client or issuer.client_id,
            RELAY_COGNITO_JWKS_URL=issuer.jwks_url(jwks_pool or pool or issuer.pool_id),
        )
    env.update(extra)
    return env


def build(store, issuer, *, clock=time.time, http=None, **kw):
    cfg = load_config(make_env(issuer, **kw), role="web")
    app = create_app(cfg, Deps(store=store, http=http or issuer.http(), clock=clock))
    return app.test_client()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def seed_events(store) -> None:
    for tenant, n in (("acme", 2), ("other", 1)):
        for i in range(n):
            store.ingest(key=f"{tenant}-{i}", tenant=tenant, source="ingest", basis="native", payload='{"type":"ContactCreate"}', sinks=["slack"], window_s=None)


@pytest.fixture
def client(store, issuer):
    return build(store, issuer)


# ---- sign in works: groups become roles, the tenant comes from the id token --------------------------------------


@pytest.mark.parametrize("use", ["access", "id"])
def test_an_admin_token_is_an_admin_and_a_member_token_is_a_member(client, issuer, use):
    admin = client.get("/me", headers=bearer(issuer.token("ada", use)))
    member = client.get("/me", headers=bearer(issuer.token("bea", use)))
    assert admin.status_code == 200 and admin.get_json()["role"] == "admin" and admin.get_json()["groups"] == ["admin"]
    assert member.status_code == 200 and member.get_json()["role"] == "member" and member.get_json()["groups"] == ["member"]


def test_the_tenant_is_read_from_the_id_token_and_an_access_token_carries_none(client, issuer):
    assert client.get("/me", headers=bearer(issuer.token("bea", "id"))).get_json()["tenant"] == "acme"
    assert client.get("/me", headers=bearer(issuer.token("cy", "id"))).get_json()["tenant"] == "other"
    assert client.get("/me", headers=bearer(issuer.token("bea", "access"))).get_json()["tenant"] is None


def test_a_user_in_no_group_is_signed_in_but_gets_403_everywhere(client, issuer):
    assert client.get("/me", headers=bearer(issuer.token("bea", "id"))).status_code == 200  # control
    for use in ("access", "id"):
        h = bearer(issuer.token("dee", use))
        assert client.get("/me", headers=h).status_code == 403
        assert client.get("/tenants/acme/summary", headers=h).status_code == 403
        assert client.post("/admin/replay", headers=h, json={"event_id": "x"}).status_code == 403


def test_an_admin_group_member_passes_the_admin_gate_and_a_member_does_not(client, issuer):
    body = {"event_id": "no-such-event"}
    assert client.post("/admin/replay", headers=bearer(issuer.token("ada", "access")), json=body).status_code == 404  # past the gate, the event is unknown
    assert client.post("/admin/replay", headers=bearer(issuer.token("ada", "id")), json=body).status_code == 404
    assert client.post("/admin/replay", headers=bearer(issuer.token("bea", "access")), json=body).status_code == 403
    assert client.post("/admin/backfill", headers=bearer(issuer.token("bea", "id")), json=body).status_code == 403
    assert client.post("/admin/replay", json=body).status_code == 401


def test_a_member_reads_only_their_own_tenant_and_an_admin_reads_any(store, issuer, client):
    seed_events(store)
    own = client.get("/tenants/acme/summary", headers=bearer(issuer.token("bea", "id")))
    assert own.status_code == 200 and own.get_json()["events"] == 2 and own.get_json()["deliveries"] == {"pending": 2}
    assert client.get("/tenants/other/summary", headers=bearer(issuer.token("bea", "id"))).status_code == 403
    assert client.get("/tenants/acme/summary", headers=bearer(issuer.token("cy", "id"))).status_code == 403
    assert client.get("/tenants/other/summary", headers=bearer(issuer.token("cy", "id"))).get_json()["events"] == 1
    for t, n in (("acme", 2), ("other", 1)):
        assert client.get(f"/tenants/{t}/summary", headers=bearer(issuer.token("ada", "access"))).get_json()["events"] == n
    assert client.get("/tenants/nowhere/summary", headers=bearer(issuer.token("ada", "access"))).status_code == 404


def test_a_member_with_an_access_token_has_no_tenant_and_is_refused_a_tenant_route(client, issuer):
    assert client.get("/tenants/acme/summary", headers=bearer(issuer.token("bea", "id"))).status_code == 200  # control
    assert client.get("/tenants/acme/summary", headers=bearer(issuer.token("bea", "access"))).status_code == 403


# ---- the existing routes keep their own credentials --------------------------------------------------------------


def test_the_static_admin_token_still_works_beside_cognito_and_the_ingest_route_takes_no_cognito_token(client, issuer):
    assert client.post("/admin/replay", headers=bearer(ADMIN_TOKEN), json={"event_id": "x"}).status_code == 404  # past the gate
    assert client.post("/admin/replay", headers=bearer("a-wrong-static-token-0123"), json={"event_id": "x"}).status_code == 401
    ingest = {"Authorization": f"Bearer {INGEST_TOKEN}", "Idempotency-Key": "k1", "Content-Type": "application/json"}
    assert client.post("/ingest", headers=ingest, data="{}").status_code in (200, 503)  # control: the ingest token is read, never a 401
    for use in ("access", "id"):
        h = {**ingest, "Authorization": f"Bearer {issuer.token('ada', use)}"}
        assert client.post("/ingest", headers=h, data="{}").status_code == 401


def test_with_the_setting_off_nothing_changes_and_the_cognito_routes_do_not_exist(store, issuer):
    off = build(store, issuer, enabled=False)
    token = issuer.token("ada", "access")
    assert off.get("/me", headers=bearer(token)).status_code == 404
    assert off.get("/tenants/acme/summary", headers=bearer(token)).status_code == 404
    assert off.post("/admin/replay", headers=bearer(token), json={"event_id": "x"}).status_code == 401  # a token that is not the static one
    assert off.post("/admin/replay", headers=bearer(ADMIN_TOKEN), json={"event_id": "x"}).status_code == 404  # control: the static token still passes
    no_admin = build(store, issuer, enabled=False, admin_token=False)
    assert no_admin.post("/admin/replay", headers=bearer(token), json={"event_id": "x"}).status_code == 404


def test_cognito_alone_can_open_the_admin_routes_when_no_static_token_is_set(store, issuer):
    c = build(store, issuer, admin_token=False)
    assert c.post("/admin/replay", headers=bearer(issuer.token("ada", "access")), json={"event_id": "x"}).status_code == 404
    assert c.post("/admin/replay", headers=bearer(ADMIN_TOKEN), json={"event_id": "x"}).status_code == 401


# ---- refusals ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("use", ["access", "id"])
def test_an_expired_token_is_refused(store, issuer, use):
    token = issuer.token("ada", use)
    assert build(store, issuer).get("/me", headers=bearer(token)).status_code == 200  # control
    later = build(store, issuer, clock=lambda: time.time() + 2 * 3600)
    assert later.get("/me", headers=bearer(token)).status_code == 401


@pytest.mark.parametrize("use", ["access", "id"])
def test_a_token_for_another_app_client_is_refused(store, issuer, use):
    assert build(store, issuer).get("/me", headers=bearer(issuer.token("ada", use))).status_code == 200  # control
    second = issuer.token("ada", use, other_client=True)
    assert build(store, issuer, client=issuer.other_client_id).get("/me", headers=bearer(second)).status_code == 200  # the token itself is sound
    assert build(store, issuer).get("/me", headers=bearer(second)).status_code == 401


def test_a_token_from_another_user_pool_is_refused(store, issuer):
    token = issuer.token("ada", "access")
    assert build(store, issuer).get("/me", headers=bearer(token)).status_code == 200  # control
    other_pool = build(store, issuer, pool=issuer.other_pool_id)  # the keys still verify, so only the issuer check can refuse it
    assert other_pool.get("/me", headers=bearer(token)).status_code == 401


@pytest.mark.parametrize("use", ["access", "id"])
def test_a_tampered_signature_or_payload_is_refused(client, issuer, use):
    token = issuer.token("bea", use)
    assert client.get("/me", headers=bearer(token)).status_code == 200  # control
    head, payload, sig = token.split(".")
    flipped = sig[:-3] + ("AAA" if not sig.endswith("AAA") else "BBB")
    assert client.get("/me", headers=bearer(f"{head}.{payload}.{flipped}")).status_code == 401
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["cognito:groups"] = ["admin"]
    forged = b64(json.dumps(claims).encode())
    assert client.get("/me", headers=bearer(f"{head}.{forged}.{sig}")).status_code == 401
    assert client.post("/admin/replay", headers=bearer(f"{head}.{forged}.{sig}"), json={"event_id": "x"}).status_code == 401


def test_a_token_signed_by_a_key_cognito_never_published_is_refused_even_with_every_claim_right(client, issuer):
    claims = claims_for(issuer.pool_id, issuer.client_id, "access", group="admin")
    attacker = local_key(9)
    kid = "local-1" if issuer.kind == "local" else "dummy"
    assert client.get("/me", headers=bearer(issuer.token("ada", "access"))).status_code == 200  # control
    assert client.get("/me", headers=bearer(mint(attacker, kid, claims))).status_code == 401


def test_the_none_and_hmac_algorithms_are_refused_by_name(client, issuer):
    claims = claims_for(issuer.pool_id, issuer.client_id, "access", group="admin")
    signing_input = b64(json.dumps({"alg": "none", "kid": "x"}).encode()) + "." + b64(json.dumps(claims).encode())
    assert client.get("/me", headers=bearer(signing_input + ".c2ln")).status_code == 401
    assert client.get("/me", headers=bearer(signing_input + ".")).status_code == 401
    hs = b64(json.dumps({"alg": "HS256", "kid": "x"}).encode()) + "." + b64(json.dumps(claims).encode()) + ".c2ln"
    assert client.get("/me", headers=bearer(hs)).status_code == 401


@pytest.mark.parametrize("value", ["", "Bearer", "Bearer ", "Bearer not-a-token", "Bearer a.b.c", "Bearer ....", "Basic abc", "Bearer " + "a." * 5000])
def test_a_malformed_or_missing_credential_is_a_401_that_names_no_reason(client, issuer, value):
    assert client.get("/me", headers=bearer(issuer.token("bea", "id"))).status_code == 200  # control
    res = client.get("/me", headers={"Authorization": value} if value else {})
    assert res.status_code == 401 and res.get_json() == {"ok": False, "error": "unauthorised"}


def test_a_refresh_token_or_a_made_up_token_use_is_refused(store):
    issuer = LocalIssuer()  # a made up token_use needs a signing key the test holds, which the emulator's is not
    c, key = build(store, issuer), issuer.key
    assert c.get("/me", headers=bearer(mint(key, "local-1", claims_for(issuer.pool_id, issuer.client_id, "access", group="admin")))).status_code == 200  # control
    for use in ("refresh", "", "ID", None):
        claims = claims_for(issuer.pool_id, issuer.client_id, "access", group="admin", token_use=use)
        assert c.get("/me", headers=bearer(mint(key, "local-1", claims))).status_code == 401


def test_keys_that_cannot_be_fetched_are_a_503_and_not_a_claim_that_the_token_is_bad(store, issuer):
    token = issuer.token("ada", "access")

    class Dead:
        def request(self, *a, **kw):
            raise HttpConnectError("ConnectError")

    assert build(store, issuer).get("/me", headers=bearer(token)).status_code == 200  # control
    res = build(store, issuer, http=Dead()).get("/me", headers=bearer(token))
    assert res.status_code == 503 and res.get_json()["error"] == "auth-keys"


def test_the_keys_are_cached_and_a_stream_of_unknown_key_ids_costs_one_fetch(store, issuer):
    http = issuer.http()
    c = build(store, issuer, http=http)
    for _ in range(8):
        assert c.get("/me", headers=bearer(issuer.token("ada", "access"))).status_code == 200
    assert len(http.urls) == 1
    key = local_key(7)
    for i in range(12):
        forged = mint(key, f"forged-{i}", claims_for(issuer.pool_id, issuer.client_id, "access", group="admin"))
        assert c.get("/me", headers=bearer(forged)).status_code == 401
    assert len(http.urls) == 1
    assert http.urls[0] == issuer.jwks_url(issuer.pool_id)


# ---- the verifier by itself: claims, boundaries and the key cache -----------------------------------------------


def verifier(world: FakeJwks, clock: Clock, pool="us-east-1_UnitPool1", client="unitclient"):
    return CognitoVerifier(CognitoCfg(pool, client, "http://127.0.0.1:9/jwks"), world, clock)


def unit_token(clock: Clock, key=None, kid="k1", **over) -> str:
    return mint(key or local_key(1), kid, claims_for("us-east-1_UnitPool1", "unitclient", "access", now=clock.t, group="member", **over))


def test_the_expiry_boundary_is_exclusive_and_a_future_issue_time_is_refused():
    clock, world = Clock(), FakeJwks({"k1": local_key(1)})
    v = verifier(world, clock)
    token = unit_token(clock)
    clock.t += 3599
    assert v.verify(token).role == "member"
    clock.t += 1
    with pytest.raises(CognitoError) as e:
        v.verify(token)
    assert e.value.reason == "token-expired"
    clock.t = 1_800_000_000.0
    assert v.verify(unit_token(clock, iat=int(clock.t) + 60)).role == "member"
    with pytest.raises(CognitoError) as e:
        v.verify(unit_token(clock, iat=int(clock.t) + 61))
    assert e.value.reason == "token-not-yet-valid"


@pytest.mark.parametrize("alg", ["none", "HS256", "RS384", "RS512", "ES256", "rs256", None])
def test_only_rs256_is_accepted_even_when_the_signature_is_a_genuine_rs256_one(alg):
    clock, world = Clock(), FakeJwks({"k1": local_key(1)})
    v = verifier(world, clock)
    claims = claims_for("us-east-1_UnitPool1", "unitclient", "access", now=clock.t, group="member")
    assert v.verify(mint(local_key(1), "k1", claims)).role == "member"  # control
    with pytest.raises(CognitoError) as e:
        v.verify(mint(local_key(1), "k1", claims, alg=alg))
    assert e.value.reason == "token-alg"


def test_a_retired_key_keeps_working_until_the_cache_expires_and_the_cache_is_not_refetched_before_then():
    clock = Clock()
    world = FakeJwks({"k1": local_key(1)}, clock=clock)
    v = verifier(world, clock)
    assert v.verify(unit_token(clock)).role == "member"
    world.published = {"k2": local_key(2)}  # k1 is retired, k2 is new
    for _ in range(29):  # inside the hour, requests spaced past the refetch cooldown still use the cache
        clock.t += 120
        assert v.verify(unit_token(clock)).role == "member"
    assert len(world.log) == 1
    clock.t += 3600 - 29 * 120
    with pytest.raises(CognitoError) as e:  # the hour is up: the keys are fetched again and k1 is gone
        v.verify(unit_token(clock))
    assert e.value.reason == "token-kid-unknown" and len(world.log) == 2
    assert v.verify(unit_token(clock, key=local_key(2), kid="k2")).role == "member"


@pytest.mark.parametrize(
    "over, reason",
    [
        ({"iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_Other"}, "token-issuer"),
        ({"iss": "https://evil.example/us-east-1_UnitPool1"}, "token-issuer"),
        ({"client_id": "someoneelse"}, "token-client"),
        ({"client_id": ["unitclient"]}, "token-client"),
        ({"token_use": "refresh"}, "token-use"),
        ({"exp": "9999999999"}, "token-expired"),
        ({"exp": True}, "token-expired"),
        ({"iat": None}, "token-not-yet-valid"),
        ({"sub": ""}, "token-malformed"),
    ],
)
def test_each_claim_check_refuses_on_its_own(over, reason):
    clock, world = Clock(), FakeJwks({"k1": local_key(1)})
    v = verifier(world, clock)
    assert v.verify(unit_token(clock)).sub  # control
    with pytest.raises(CognitoError) as e:
        v.verify(unit_token(clock, **over))
    assert e.value.reason == reason


def test_an_access_token_is_judged_by_client_id_and_an_id_token_by_aud():
    clock, world = Clock(), FakeJwks({"k1": local_key(1)})
    v = verifier(world, clock)
    ok_id = mint(local_key(1), "k1", claims_for("us-east-1_UnitPool1", "unitclient", "id", now=clock.t, group="admin", tenant="acme"))
    assert v.verify(ok_id).tenant == "acme"
    wrong_aud = mint(local_key(1), "k1", claims_for("us-east-1_UnitPool1", "unitclient", "id", now=clock.t, aud="x"))
    with pytest.raises(CognitoError):
        v.verify(wrong_aud)
    # An id token that carries the right value in `client_id` instead of `aud` is not an id token for this client.
    swapped = mint(local_key(1), "k1", claims_for("us-east-1_UnitPool1", "unitclient", "id", now=clock.t, aud="x", client_id="unitclient"))
    with pytest.raises(CognitoError):
        v.verify(swapped)


@pytest.mark.parametrize(
    "groups, role",
    [(["admin"], "admin"), (["member"], "member"), (["member", "admin"], "admin"), (["admin", "member"], "admin"), (["Admin"], None), (["other"], None), ([], None), ("admin", None), (None, None)],
)
def test_the_group_claim_maps_to_a_role_and_unknown_or_odd_values_map_to_none(groups, role):
    clock, world = Clock(), FakeJwks({"k1": local_key(1)})
    claims = claims_for("us-east-1_UnitPool1", "unitclient", "access", now=clock.t)
    claims["cognito:groups"] = groups
    assert verifier(world, clock).verify(mint(local_key(1), "k1", claims)).role == role


def test_a_key_that_is_too_small_or_not_for_signing_is_never_used():
    clock = Clock()
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    world = FakeJwks({"k1": local_key(1)})
    original = world.request

    def serve(*a, **kw):
        res = original(*a, **kw)
        doc = json.loads(res.text)
        doc["keys"].append({**jwk(small, "small"), "n": b64(small.public_key().public_numbers().n.to_bytes(128, "big"))})
        doc["keys"].append({**jwk(local_key(2), "enc"), "use": "enc"})
        res.text = json.dumps(doc)
        return res

    world.request = serve
    v = verifier(world, clock)
    claims = claims_for("us-east-1_UnitPool1", "unitclient", "access", now=clock.t, group="member")
    assert v.verify(mint(local_key(1), "k1", claims)).role == "member"  # control
    for key, kid in ((small, "small"), (local_key(2), "enc")):
        with pytest.raises(CognitoError) as e:
            v.verify(mint(key, kid, claims))
        assert e.value.reason == "token-kid-unknown"


def test_a_failed_first_fetch_is_unavailable_and_so_is_the_next_call_a_moment_later():
    clock, world = Clock(), FakeJwks({"k1": local_key(1)})
    world.down = True
    v = verifier(world, clock)
    token = unit_token(clock)
    for _ in range(3):
        with pytest.raises(CognitoUnavailable):
            v.verify(token)
        clock.t += 1
    assert len(world.log) == 1  # one attempt in the cooldown, not one per request
    world.down = False
    clock.t += 60
    assert v.verify(unit_token(clock)).role == "member"


def test_an_unusable_key_document_is_unavailable_and_not_a_pass():
    clock = Clock()

    class Junk:
        def __init__(self, status, text):
            self.status, self.text = status, text

        def request(self, *a, **kw):
            return HttpResult(status=self.status, text=self.text)

    for status, text in ((500, "{}"), (200, "not json"), (200, "{}"), (200, '{"keys": [{"kty": "oct", "kid": "k1"}]}'), (200, "[]")):
        with pytest.raises(CognitoUnavailable):
            verifier(Junk(status, text), clock).verify(unit_token(clock))


def test_region_and_issuer_come_from_the_pool_id():
    assert region_of("eu-west-2_AbC123") == "eu-west-2"
    assert issuer_for("us-east-1_AbC123") == "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_AbC123"
    for bad in ("", "AbC123", "us-east-1", "us-east-1_", "US-EAST-1_abc", "us-east-1_a/b"):
        with pytest.raises(ValueError):
            region_of(bad)


@pytest.mark.parametrize("seed", range(40))
def test_the_key_cache_holds_its_invariants_over_random_worlds(seed):
    """Steps over time with carried state: time jumps, key rotation, outages, and tokens signed by published, retired and never published keys, each
    with or without a claim defect. Invariants: (1) nothing signed by a key that was never published, or carrying a defect, is ever accepted;
    (2) the verifier accepts exactly what the last good key document it fetched allows, so an outage keeps the cached keys working and a rotation
    takes effect at the next successful fetch; (3) two fetch attempts are never closer than the cooldown; (4) a minute after the last attempt, with the
    endpoint up, a valid token from a currently published key is accepted."""
    rng = random.Random(seed)
    clock = Clock()
    world = FakeJwks({"k0": local_key(10)}, clock=clock)
    v = verifier(world, clock)
    ever = {"k0": local_key(10)}
    spare = iter(range(11, 40))
    never = local_key(99)
    last_good: set[str] | None = None

    def judge(kid, key, defect):
        nonlocal last_good
        over = {"exp": int(clock.t) - 1} if defect else {}
        token = mint(key, kid, claims_for("us-east-1_UnitPool1", "unitclient", "access", now=clock.t, group="member", **over))
        before = len(world.log)
        try:
            v.verify(token)
            outcome = "accepted"
        except CognitoError:
            outcome = "refused"
        except CognitoUnavailable:
            outcome = "unavailable"
        for _t, status, kids in world.log[before:]:
            if status == "ok":
                last_good = kids
        return outcome

    for _ in range(60):
        clock.t += rng.choice([0, 1, 5, 30, 59, 61, 400, 4000])
        roll = rng.random()
        if roll < 0.15:
            n = next(spare)
            ever[f"k{n}"] = local_key(n)
            world.published[f"k{n}"] = ever[f"k{n}"]
        elif roll < 0.25 and len(world.published) > 1:
            world.published.pop(rng.choice(sorted(world.published)))
        elif roll < 0.4:
            world.down = not world.down
        pick = rng.random()
        if pick < 0.15:
            kid, key = "k-never", never
        else:
            kid = rng.choice(sorted(ever))
            key = ever[kid]
        defect = rng.random() < 0.25
        outcome = judge(kid, key, defect)
        if kid == "k-never":
            assert outcome != "accepted", f"seed {seed}: a key that was never published was accepted"
            continue
        if outcome == "unavailable":
            assert last_good is None, f"seed {seed}: unavailable although a good key document was fetched before"
            continue
        should = (not defect) and last_good is not None and kid in last_good
        assert (outcome == "accepted") == should, f"seed {seed}: {kid} defect={defect} last_good={last_good} got {outcome}"
    attempts = [t for t, _s, _k in world.log]
    assert all(b - a >= 60 for a, b in zip(attempts, attempts[1:])), f"seed {seed}: fetch attempts closer than the cooldown: {attempts}"
    # liveness: after the cooldown, with the endpoint up, a currently published key works
    world.down = False
    clock.t += 61
    kid = sorted(world.published)[0]
    assert judge(kid, ever[kid], False) == "accepted"


# ---- configuration ----------------------------------------------------------------------------------------------


COG = {"RELAY_AUTH_COGNITO": "1", "RELAY_COGNITO_USER_POOL_ID": "us-east-1_AbCdEfGhI", "RELAY_COGNITO_APP_CLIENT_ID": "1abcdefghijklmnopqrstuvwx"}


def cfg_env(**over):
    env = {"RELAY_ENV": "test", "RELAY_INGEST_TOKEN": INGEST_TOKEN, **COG}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


def test_cognito_is_off_unless_the_switch_is_one_and_the_pool_and_client_are_ignored_when_off():
    assert load_config(cfg_env(RELAY_AUTH_COGNITO=None), role="web").cognito is None
    assert load_config(cfg_env(RELAY_AUTH_COGNITO="0"), role="web").cognito is None
    cfg = load_config(cfg_env(), role="web")
    assert cfg.cognito == CognitoCfg("us-east-1_AbCdEfGhI", "1abcdefghijklmnopqrstuvwx", None)
    assert cfg.cognito.issuer == "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_AbCdEfGhI"
    assert load_config(cfg_env(RELAY_AUTH_COGNITO="0", RELAY_COGNITO_USER_POOL_ID="garbage"), role="web").cognito is None


@pytest.mark.parametrize(
    "over",
    [
        {"RELAY_AUTH_COGNITO": "yes"},
        {"RELAY_AUTH_COGNITO": "true"},
        {"RELAY_COGNITO_USER_POOL_ID": None},
        {"RELAY_COGNITO_USER_POOL_ID": "not-a-pool"},
        {"RELAY_COGNITO_USER_POOL_ID": "us-east-1_a/b"},
        {"RELAY_COGNITO_APP_CLIENT_ID": None},
        {"RELAY_COGNITO_APP_CLIENT_ID": "UPPER"},
        {"RELAY_COGNITO_APP_CLIENT_ID": "has space"},
    ],
)
def test_a_bad_or_missing_cognito_setting_stops_the_start(over):
    assert load_config(cfg_env(), role="web").cognito is not None  # control
    with pytest.raises(ConfigError):
        load_config(cfg_env(**over), role="web")


def test_the_emulator_key_address_is_refused_in_prod_and_must_be_local_elsewhere():
    url = "http://127.0.0.1:5000/us-east-1_AbCdEfGhI/.well-known/jwks.json"
    assert load_config(cfg_env(RELAY_COGNITO_JWKS_URL=url), role="web").cognito.jwks_url == url
    prod = cfg_env(RELAY_COGNITO_JWKS_URL=url, RELAY_ENV="prod", DATABASE_URL="postgresql://x")
    with pytest.raises(ConfigError, match="prod"):
        load_config(prod, role="web")
    assert load_config({**prod, "RELAY_COGNITO_JWKS_URL": ""}, role="web").cognito.jwks_url is None
    with pytest.raises(ConfigError):
        load_config(cfg_env(RELAY_COGNITO_JWKS_URL="https://keys.example.com/jwks"), role="web")


def test_the_worker_role_never_reads_the_cognito_settings():
    assert load_config(cfg_env(RELAY_COGNITO_USER_POOL_ID="garbage"), role="worker").cognito is None
