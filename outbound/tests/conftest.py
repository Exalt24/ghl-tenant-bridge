"""Shared fixtures.

Every stand-in is used through a fixture that runs a POSITIVE CONTROL first: a valid request, built here with plain urllib and none of the package's code,
must be accepted before any test may rely on a refusal. Without it a broken request would pass for a successful refusal.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

from outbound import redact

from .fakes._base import FakeClock
from .fakes.acquisity import KEY as ACQUISITY_KEY
from .fakes.acquisity import WS as ACQUISITY_WS
from .fakes.acquisity import FakeAcquisity
from .fakes.smartlead import KEY as SMARTLEAD_KEY
from .fakes.smartlead import FakeSmartlead
from .fakes.highlevel import LOCATION, PIPELINE, STAGE, TOKEN, FakeHighLevel
from .fakes.hunter import KEY as HUNTER_KEY
from .fakes.hunter import FakeHunter
from .fakes.instantly import KEY as INSTANTLY_KEY
from .fakes.instantly import FakeInstantly
from .fakes.verifiers import MV_KEY, NB_KEY, ZB_KEY, FakeMillionVerifier, FakeNeverBounce, FakeZeroBounce


def raw_get(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"{}")


def raw_post(url: str, body: dict, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"{}")


@pytest.fixture(autouse=True)
def _clean_redaction():
    redact.forget_all()
    yield
    redact.forget_all()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def _session(cls):
    server = cls().start()
    yield server
    server.stop()


@pytest.fixture(scope="session")
def _mv_server():
    yield from _session(FakeMillionVerifier)


@pytest.fixture(scope="session")
def _nb_server():
    yield from _session(FakeNeverBounce)


@pytest.fixture(scope="session")
def _zb_server():
    yield from _session(FakeZeroBounce)


@pytest.fixture(scope="session")
def _instantly_server():
    yield from _session(FakeInstantly)


@pytest.fixture(scope="session")
def _hunter_server():
    yield from _session(FakeHunter)


@pytest.fixture(scope="session")
def _ghl_server():
    yield from _session(FakeHighLevel)


def _ready(server, control):
    server.reset()
    control(server)
    server.reset()
    return server


@pytest.fixture
def mv(_mv_server):
    def control(s):
        status, body = raw_get(f"{s.base}/api/v3/?" + urllib.parse.urlencode({"api": MV_KEY, "email": "control@example.com", "timeout": 10}))
        assert status == 200 and body["result"] == "ok" and body["error"] == "", "positive control failed: the MillionVerifier stand-in rejects a valid request"
        status, body = raw_get(f"{s.base}/api/v3/?" + urllib.parse.urlencode({"api": "wrong", "email": "control@example.com"}))
        assert body.get("error") == "invalid_api_key", "positive control failed: the MillionVerifier stand-in accepts a wrong key"

    return _ready(_mv_server, control)


@pytest.fixture
def nb(_nb_server):
    def control(s):
        status, body = raw_get(f"{s.base}/v4.2/single/check?" + urllib.parse.urlencode({"key": NB_KEY, "email": "a+b@example.com"}))
        assert status == 200 and body["status"] == "success" and body["result"] == "valid", "positive control failed: the NeverBounce stand-in rejects a valid request"
        status, body = raw_get(f"{s.base}/v4.2/single/check?" + urllib.parse.urlencode({"key": "wrong", "email": "a@example.com"}))
        assert body["status"] == "auth_failure", "positive control failed: the NeverBounce stand-in accepts a wrong key"

    return _ready(_nb_server, control)


@pytest.fixture
def zb(_zb_server):
    def control(s):
        status, body = raw_get(f"{s.base}/v2/validate?" + urllib.parse.urlencode({"api_key": ZB_KEY, "email": "valid@example.com", "ip_address": ""}))
        assert status == 200 and body["status"] == "valid" and body["address"] == "valid@example.com", "positive control failed: the ZeroBounce stand-in rejects a valid request"
        status, body = raw_get(f"{s.base}/v2/validate?" + urllib.parse.urlencode({"api_key": "wrong", "email": "valid@example.com"}))
        assert "error" in body, "positive control failed: the ZeroBounce stand-in accepts a wrong key"

    return _ready(_zb_server, control)


@pytest.fixture
def instantly_fake(_instantly_server):
    def control(s):
        headers = {"Authorization": f"Bearer {INSTANTLY_KEY}"}
        status, body = raw_post(f"{s.base}/api/v2/leads/add", {"campaign_id": "c1", "leads": [{"email": "control@example.com"}], "idempotency_key": "control"}, headers)
        assert status == 200 and body["leads_uploaded"] == 1 and body["created_leads"][0]["email"] == "control@example.com", "positive control failed: the Instantly stand-in rejects a valid upload"
        status, body = raw_post(f"{s.base}/api/v2/leads/add", {"campaign_id": "c1", "leads": [{"email": "control@example.com"}]}, {"Authorization": "Bearer nope"})
        assert status == 401, "positive control failed: the Instantly stand-in accepts a wrong key"

    return _ready(_instantly_server, control)


@pytest.fixture(scope="session")
def _smartlead_server():
    yield from _session(FakeSmartlead)


@pytest.fixture(scope="session")
def _acquisity_server():
    yield from _session(FakeAcquisity)


@pytest.fixture
def smartlead_fake(_smartlead_server):
    def control(s):
        headers = {"Authorization": f"Bearer {SMARTLEAD_KEY}"}
        status, body = raw_post(f"{s.base}/api/v1/campaigns/create", {"name": "control"}, headers)
        assert status == 200 and body["ok"] is True and isinstance(body["id"], int), "positive control failed: the Smartlead stand-in rejects a valid campaign"
        status, body = raw_post(f"{s.base}/api/v1/campaigns/{body['id']}/leads", {"lead_list": [{"email": "control@example.com"}]}, headers)
        assert status == 200 and body["upload_count"] == 1, "positive control failed: the Smartlead stand-in rejects a valid lead"
        status, body = raw_post(f"{s.base}/api/v1/campaigns/create", {"name": "control"}, {"Authorization": "Bearer nope"})
        assert status == 401, "positive control failed: the Smartlead stand-in accepts a wrong key"

    return _ready(_smartlead_server, control)


@pytest.fixture
def acquisity_fake(_acquisity_server):
    def control(s):
        headers = {"Authorization": f"Bearer {ACQUISITY_KEY}"}
        status, body = raw_get(f"{s.base}/v1/me", headers)
        assert status == 200 and body["data"]["workspace"]["id"] == ACQUISITY_WS, "positive control failed: the Acquisity stand-in rejects a valid key"
        status, body = raw_post(f"{s.base}/v1/workspaces/{ACQUISITY_WS}/campaigns", {"name": "control"}, {**headers, "Idempotency-Key": "control"})
        assert status == 202 and body["status"] == "queued", "positive control failed: the Acquisity stand-in rejects a valid campaign"
        status, body = raw_get(f"{s.base}/v1/me", {"Authorization": "Bearer nope"})
        assert status == 401, "positive control failed: the Acquisity stand-in accepts a wrong key"

    return _ready(_acquisity_server, control)


@pytest.fixture
def hunter(_hunter_server):
    def control(s):
        s.people["control@acme.example"] = {"name": {"givenName": "Con", "familyName": "Trol"}}
        s.companies["acme.example"] = {"name": "Acme"}
        status, body = raw_get(f"{s.base}/v2/people/find?" + urllib.parse.urlencode({"email": "control@acme.example"}), {"X-API-KEY": HUNTER_KEY})
        assert status == 200 and body["data"]["name"]["givenName"] == "Con", "positive control failed: the Hunter stand-in rejects a valid person lookup"
        status, body = raw_get(f"{s.base}/v2/companies/find?" + urllib.parse.urlencode({"domain": "acme.example"}), {"X-API-KEY": HUNTER_KEY})
        assert status == 200 and body["data"]["name"] == "Acme", "positive control failed: the Hunter stand-in rejects a valid company lookup"
        status, _ = raw_get(f"{s.base}/v2/people/find?" + urllib.parse.urlencode({"email": "control@acme.example"}), {"X-API-KEY": "wrong"})
        assert status == 401, "positive control failed: the Hunter stand-in accepts a wrong key"
        status, _ = raw_get(f"{s.base}/v2/people/find?" + urllib.parse.urlencode({"email": "nobody@acme.example"}), {"X-API-KEY": HUNTER_KEY})
        assert status == 404, "positive control failed: the Hunter stand-in invents people"

    return _ready(_hunter_server, control)


@pytest.fixture
def ghl_fake(_ghl_server):
    def control(s):
        headers = {"Authorization": f"Bearer {TOKEN}", "Version": "v3"}
        status, body = raw_post(f"{s.base}/contacts/upsert", {"locationId": LOCATION, "email": "control@example.com"}, headers)
        assert status == 201 and body["new"] is True, "positive control failed: the HighLevel stand-in rejects a valid upsert"
        cid = body["contact"]["id"]
        status, body = raw_post(f"{s.base}/opportunities/", {"pipelineId": PIPELINE, "locationId": LOCATION, "name": "control", "status": "open", "contactId": cid}, headers)
        assert status == 201 and body["opportunity"]["id"], "positive control failed: the HighLevel stand-in rejects a valid opportunity"
        status, body = raw_post(f"{s.base}/opportunities/", {"pipelineId": PIPELINE, "locationId": LOCATION, "name": "control", "status": "open", "contactId": cid}, headers)
        assert status == 400 and body["code"] == "OPPORTUNITY_NO_DUPLICATE", "positive control failed: the HighLevel stand-in allows a second opportunity"
        status, _ = raw_post(f"{s.base}/contacts/upsert", {"locationId": LOCATION, "email": "x@example.com"}, {"Authorization": f"Bearer {TOKEN}"})
        assert status == 401, "positive control failed: the HighLevel stand-in accepts a request with no Version header"

    return _ready(_ghl_server, control)


ENV = {
    "MV_KEY": MV_KEY,
    "NB_KEY": NB_KEY,
    "ZB_KEY": ZB_KEY,
    "HUNTER_KEY": HUNTER_KEY,
    "INSTANTLY_KEY": INSTANTLY_KEY,
    "SMARTLEAD_KEY": SMARTLEAD_KEY,
    "ACQUISITY_KEY": ACQUISITY_KEY,
    "ACQUISITY_WORKSPACE": ACQUISITY_WS,
    "GHL_TOKEN": TOKEN,
    "GHL_LOCATION": LOCATION,
    "GHL_PIPELINE": PIPELINE,
    "GHL_STAGE": STAGE,
}


@pytest.fixture
def env() -> dict[str, str]:
    return dict(ENV)
