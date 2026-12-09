"""Amazon Cognito sign-in for the human routes: verify an access or ID token against the user pool's public keys.

A token is checked here and nowhere else, with the `cryptography` package the relay already uses for the HighLevel signature (no JWT library and no AWS
SDK). The order is: shape, algorithm, key, signature, and only then the claims, so nothing in an unsigned payload is believed.

  alg        exactly RS256. `none` and the HMAC family are refused by name, which closes the key confusion attack.
  kid        must name a key in the pool's JWKS. The JWKS is cached for an hour; an unknown kid triggers one refetch per minute at most, so a stream of
             forged key ids cannot turn into a stream of requests to Cognito.
  iss        exactly https://cognito-idp.<region>.amazonaws.com/<pool id>.
  token_use  `access` or `id`, nothing else (a refresh token or a made up value is refused).
  client     an access token carries `client_id`, an ID token carries `aud`; either must equal the app client.
  exp        the token must not have expired. `iat` may not be in the future.

The groups claim (`cognito:groups`) maps to a role: `admin` or `member`. A token with neither group is a valid sign-in with no role, and the caller
answers 403. The tenant comes from `custom:tenant`, which only an ID token carries.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .http import Http, HttpError

__all__ = ["CognitoCfg", "CognitoError", "CognitoUnavailable", "CognitoVerifier", "Principal", "issuer_for", "region_of"]

POOL_ID_RE = re.compile(r"^([a-z]{2}(?:-[a-z]+)+-[0-9])_[A-Za-z0-9]+$")
CLIENT_ID_RE = re.compile(r"^[a-z0-9]{1,128}$")
MAX_TOKEN_CHARS = 8192
JWKS_TTL_S = 3600.0
JWKS_REFETCH_COOLDOWN_S = 60.0
JWKS_FETCH_TIMEOUT_S = 5.0
JWKS_MAX_TEXT = 64 * 1024
MIN_RSA_BITS = 2048
TOKEN_USES = ("access", "id")
GROUP_ROLES = {"admin": "admin", "member": "member"}  # Cognito group name -> role, the names cognito.tf creates


class CognitoError(Exception):
    """The token is not acceptable. `reason` is a short code that is safe to log; the token is never in it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CognitoUnavailable(Exception):
    """The keys could not be fetched and none are cached. The caller answers 503, so the client retries instead of being told its token is bad."""


@dataclass(frozen=True)
class CognitoCfg:
    user_pool_id: str
    client_id: str
    # Only for a local Cognito compatible emulator, and only outside prod (config.py refuses it there).
    jwks_url: str | None = None

    @property
    def region(self) -> str:
        return region_of(self.user_pool_id)

    @property
    def issuer(self) -> str:
        return issuer_for(self.user_pool_id)


@dataclass(frozen=True)
class Principal:
    sub: str
    username: str
    groups: tuple[str, ...]
    role: str | None
    tenant: str | None
    token_use: str


def region_of(user_pool_id: str) -> str:
    m = POOL_ID_RE.match(user_pool_id)
    if not m:
        raise ValueError("not a user pool id")
    return m.group(1)


def issuer_for(user_pool_id: str) -> str:
    return f"https://cognito-idp.{region_of(user_pool_id)}.amazonaws.com/{user_pool_id}"


def _b64url(part: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", part):
        raise CognitoError("token-malformed")
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError):
        raise CognitoError("token-malformed") from None


def _json_object(raw: bytes) -> dict[str, Any]:
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise CognitoError("token-malformed") from None
    if not isinstance(obj, dict):
        raise CognitoError("token-malformed")
    return obj


def role_for(groups: tuple[str, ...]) -> str | None:
    """admin wins over member when a user holds both."""
    roles = {GROUP_ROLES[g] for g in groups if g in GROUP_ROLES}
    if "admin" in roles:
        return "admin"
    return "member" if "member" in roles else None


class CognitoVerifier:
    def __init__(self, cfg: CognitoCfg, http: Any = None, clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self._http = http or Http()
        self._clock = clock
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        self._fetched_at: float | None = None  # when the cache was last filled, None when it never was
        self._last_attempt: float | None = None
        self._lock = threading.Lock()
        self._url = cfg.jwks_url or f"{cfg.issuer}/.well-known/jwks.json"

    # ---- keys --------------------------------------------------------------------------------------------------
    def _fetch(self) -> dict[str, rsa.RSAPublicKey]:
        try:
            res = self._http.request("GET", self._url, headers={"Accept": "application/json"}, timeout=JWKS_FETCH_TIMEOUT_S, max_text=JWKS_MAX_TEXT)
        except HttpError:
            raise CognitoUnavailable("jwks fetch failed") from None
        if res.status != 200:
            raise CognitoUnavailable("jwks fetch refused")
        try:
            doc = json.loads(res.text)
        except ValueError:
            raise CognitoUnavailable("jwks is not json") from None
        keys: dict[str, rsa.RSAPublicKey] = {}
        for jwk in doc.get("keys", []) if isinstance(doc, dict) else []:
            if not isinstance(jwk, dict) or jwk.get("kty") != "RSA" or not isinstance(jwk.get("kid"), str):
                continue
            if jwk.get("alg", "RS256") != "RS256" or jwk.get("use", "sig") != "sig":
                continue
            try:
                n = int.from_bytes(_b64url(jwk["n"]), "big")
                e = int.from_bytes(_b64url(jwk["e"]), "big")
                key = rsa.RSAPublicNumbers(e, n).public_key()
            except (KeyError, TypeError, ValueError, CognitoError):
                continue
            if key.key_size >= MIN_RSA_BITS:
                keys[jwk["kid"]] = key
        if not keys:
            raise CognitoUnavailable("jwks holds no usable key")
        return keys

    def _key_for(self, kid: str) -> rsa.RSAPublicKey | None:
        now = self._clock()
        with self._lock:
            fresh = self._fetched_at is not None and now - self._fetched_at < JWKS_TTL_S
            if fresh and kid in self._keys:
                return self._keys[kid]
            # Either the cache is stale or the kid is new. A refetch is allowed when the cache is stale, or when the last attempt was a minute ago.
            cooled = self._last_attempt is None or now - self._last_attempt >= JWKS_REFETCH_COOLDOWN_S
            if cooled:
                self._last_attempt = now
                try:
                    self._keys = self._fetch()
                    self._fetched_at = now
                except CognitoUnavailable:
                    if not self._keys:
                        raise
                    # A stale cache still verifies signatures; Cognito rotates keys rarely and the old key stays published for a while.
            elif not self._keys:
                raise CognitoUnavailable("jwks not fetched yet and the last attempt failed a moment ago")
            return self._keys.get(kid)

    # ---- tokens ------------------------------------------------------------------------------------------------
    def verify(self, token: str) -> Principal:
        if not token or len(token) > MAX_TOKEN_CHARS:
            raise CognitoError("token-malformed")
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise CognitoError("token-malformed")
        header = _json_object(_b64url(parts[0]))
        if header.get("alg") != "RS256":
            raise CognitoError("token-alg")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise CognitoError("token-kid-unknown")
        key = self._key_for(kid)
        if key is None:
            raise CognitoError("token-kid-unknown")
        try:
            key.verify(_b64url(parts[2]), f"{parts[0]}.{parts[1]}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature:
            raise CognitoError("token-signature") from None
        claims = _json_object(_b64url(parts[1]))
        return self._check_claims(claims)

    def _check_claims(self, claims: dict[str, Any]) -> Principal:
        if claims.get("iss") != self.cfg.issuer:
            raise CognitoError("token-issuer")
        use = claims.get("token_use")
        if use not in TOKEN_USES:
            raise CognitoError("token-use")
        presented_client = claims.get("client_id") if use == "access" else claims.get("aud")
        if not isinstance(presented_client, str) or presented_client != self.cfg.client_id:
            raise CognitoError("token-client")
        now = self._clock()
        exp, iat = claims.get("exp"), claims.get("iat")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)) or exp <= now:
            raise CognitoError("token-expired")
        if isinstance(iat, bool) or not isinstance(iat, (int, float)) or iat > now + 60:
            raise CognitoError("token-not-yet-valid")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise CognitoError("token-malformed")
        raw_groups = claims.get("cognito:groups", [])
        groups = tuple(g for g in raw_groups if isinstance(g, str)) if isinstance(raw_groups, list) else ()
        tenant = claims.get("custom:tenant")
        username = claims.get("username") if use == "access" else claims.get("cognito:username")
        return Principal(
            sub=sub,
            username=username if isinstance(username, str) else sub,
            groups=groups,
            role=role_for(groups),
            tenant=tenant if isinstance(tenant, str) and tenant else None,
            token_use=use,
        )
