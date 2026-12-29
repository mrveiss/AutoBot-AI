# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``X-Credential-Ref`` names the vault secret behind a CI/CD or cloud call (#22637, #13643 AC1).

Route-level runtime tests: the real routers, the real resolver, with the secrets store stubbed at its
edge (secret lookup, coordinator read, audit emit).
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import integration_cicd, integration_cloud
from api import integration_credential_ref as ref_module
from api.envelope_secrets import get_coordinator, principal
from api.integration_credential_headers import HEADER_CREDENTIAL_REF, INTEGRATION_SCOPE_PREFIX, KIND_CICD, KIND_CLOUD
from auth_middleware import check_admin_permission
from autobot_shared.testfile_names import is_test_filename
from integrations import cicd_integration, cloud_integration
from llc.deps import get_session
from models.secret import Secret
from services.envelope_secrets_service import SecretAccessError
from services.secrets_authz import PrincipalFacts

USER = uuid.uuid4()
MY_COMPANY = "company-mine"
OTHER_COMPANY = "company-other"
REF = "ci-credentials"
CICD_JSON = {"username": "u", "password": "p"}
HOST = "ci.invalid"
STORED_CICD = {**CICD_JSON, ref_module.ALLOWED_HOST_FIELD: HOST}
#: The real factories, taken before the harness replaces them.
REAL_CICD, REAL_CLOUD = integration_cicd._create_integration, integration_cloud._create_integration
CLOUD_JSON = {"api_key": "k", "api_secret": "s", "token": "t"}


def _secret(kind=KIND_CICD, *, tags=None, active=True) -> Secret:
    return Secret(
        id=uuid.uuid4(),
        owner_id=USER,
        tags=[f"{INTEGRATION_SCOPE_PREFIX}{kind}"] if tags is None else tags,
        sealed_value={"ciphertext": "x"},
        is_active=active,
        expires_at=None,
    )


class FakeCoordinator:
    def __init__(self, stored: dict, *, refuse=False):
        self.stored, self.refuse, self.reads = stored, refuse, []
        self.held: list[Secret] = []

    async def list(self, session, *, user_id, permissions, session_id=None):
        return [*self.held]

    async def read(self, session, *, user_id, permissions, secret_id):
        self.reads.append(secret_id)
        if self.refuse:
            raise SecretAccessError("no grant")
        return json.dumps(self.stored).encode("utf-8")


class Harness:
    def __init__(self, monkeypatch):
        self.audit: list[dict] = []
        self.coordinator = FakeCoordinator(STORED_CICD)
        self.created: list[tuple] = []

        async def facts(session, user_id, permissions):
            return PrincipalFacts(user_id=str(USER), company_roles={MY_COMPANY: "member"})

        def audit(secret_id, *, accessor, actor_id, granted, reader_id=None):
            self.audit.append(
                {
                    "secret_id": secret_id,
                    "accessor": accessor,
                    "granted": granted,
                    "actor_id": actor_id,
                    "reader_id": reader_id,
                }
            )
            return True

        monkeypatch.setattr(ref_module, "resolve_principal_facts", facts)
        monkeypatch.setattr(ref_module, "record_secret_access", audit)

        class Integration:
            async def execute_action(self, action, params):
                return {"pipelines": []}

            async def test_connection(self, *a):
                raise AssertionError("not used")

        def make_cicd(provider, base_url, creds):
            if not creds:  # the target probe: the real object, holding nothing
                return REAL_CICD(provider, base_url, creds)
            self.created.append(("cicd", creds))
            return Integration()

        def make_cloud(provider, creds, extra):
            self.created.append(("cloud", creds))
            return Integration()

        monkeypatch.setattr(integration_cicd, "_create_integration", make_cicd)
        monkeypatch.setattr(integration_cloud, "_create_integration", make_cloud)

        app = FastAPI()
        app.include_router(integration_cicd.router, prefix="/cicd")
        app.include_router(integration_cloud.router, prefix="/cloud")
        app.dependency_overrides[check_admin_permission] = lambda: True
        app.dependency_overrides[principal] = lambda: (USER, set())
        app.dependency_overrides[get_session] = lambda: None
        app.dependency_overrides[get_coordinator] = lambda: self.coordinator
        self.client = TestClient(app)

    def hold(self, secret, *, company=MY_COMPANY, name=REF):
        secret.owner_vault, secret.name = f"company:{company}", name
        self.coordinator.held.append(secret)
        return secret

    def cicd(self, headers=None, base_url=f"https://{HOST}", provider="jenkins"):
        return self.client.get(f"/cicd/{provider}/pipelines", params={"base_url": base_url}, headers=headers)

    def cloud(self, headers=None):
        return self.client.get("/cloud/aws/resources", headers=headers)


@pytest.fixture
def h(monkeypatch):
    return Harness(monkeypatch)


def ref(name=REF):
    return {HEADER_CREDENTIAL_REF: name}


def test_valid_ref_hands_the_stored_json_to_the_cicd_integration(h):
    h.hold(_secret(KIND_CICD))
    assert h.cicd(ref()).status_code == 200
    assert h.created == [("cicd", CICD_JSON)]


def test_valid_ref_hands_api_key_secret_and_token_to_the_cloud_integration(h):
    h.coordinator.stored = {**CLOUD_JSON, "ignored": "x"}
    h.hold(_secret(KIND_CLOUD))
    assert h.cloud(ref()).status_code == 200
    assert h.created == [("cloud", CLOUD_JSON)]


def test_the_cloud_projection_keeps_only_present_credential_fields(h):
    """Absent credential fields stay absent (never ``None`` keys); non-credential keys are dropped (#22637)."""
    h.coordinator.stored = {"api_key": "k", "region": "eu", "ignored": "x"}
    h.hold(_secret(KIND_CLOUD))
    assert h.cloud(ref()).status_code == 200
    assert h.created == [("cloud", {"api_key": "k"})]


def test_a_non_string_cloud_credential_field_is_403(h):
    h.coordinator.stored = {**CLOUD_JSON, "password": 7}
    h.hold(_secret(KIND_CLOUD))
    assert h.cloud(ref()).status_code == 403
    assert h.created == []


def test_a_secret_of_another_company_is_403(h):
    h.hold(_secret(), company=OTHER_COMPANY)
    assert h.cicd(ref()).status_code == 403
    assert h.created == [] and h.coordinator.reads == []


def test_a_secret_without_the_integration_scope_is_403(h):
    h.hold(_secret(tags=[]))
    assert h.cicd(ref()).status_code == 403
    assert h.coordinator.reads == []


def test_a_secret_scoped_for_the_other_kind_is_403(h):
    h.hold(_secret(KIND_CLOUD))
    assert h.cicd(ref()).status_code == 403


def test_a_revoked_secret_is_403(h):
    h.hold(_secret(active=False))
    assert h.cicd(ref()).status_code == 403


def test_an_expired_secret_is_403(h):
    secret = _secret()
    secret.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    h.hold(secret)
    assert h.cicd(ref()).status_code == 403
    assert h.coordinator.reads == []


def test_an_unsealed_secret_is_403(h):
    secret = _secret()
    secret.sealed_value = None
    h.hold(secret)
    assert h.cicd(ref()).status_code == 403
    assert h.coordinator.reads == []


def test_the_same_name_in_two_of_the_callers_company_vaults_is_403(h, monkeypatch):
    async def facts(session, user_id, permissions):
        return PrincipalFacts(user_id=str(USER), company_roles={MY_COMPANY: "member", "company-second": "member"})

    monkeypatch.setattr(ref_module, "resolve_principal_facts", facts)
    h.hold(_secret())
    h.hold(_secret(), company="company-second")
    assert h.cicd(ref()).status_code == 403
    assert h.coordinator.reads == []


def test_a_missing_secret_is_403(h):
    assert h.cicd(ref("no-such-secret")).status_code == 403


def test_a_missing_header_is_403(h):
    assert h.cicd().status_code == 403


def test_a_vault_refusal_at_read_is_403(h):
    h.coordinator.refuse = True
    h.hold(_secret())
    assert h.cicd(ref()).status_code == 403


def test_a_stored_value_that_is_not_json_in_the_shape_is_403(h):
    h.coordinator.stored = ["not", "an", "object"]
    h.hold(_secret())
    assert h.cicd(ref()).status_code == 403


def test_every_read_writes_an_access_record_by_id_never_value(h):
    secret = h.hold(_secret())
    h.cicd(ref())
    h.cicd(ref())
    assert [a["granted"] for a in h.audit] == [True, True]
    assert {a["secret_id"] for a in h.audit} == {secret.id}
    assert {a["accessor"] for a in h.audit} == {f"{INTEGRATION_SCOPE_PREFIX}{KIND_CICD}"}
    assert all(
        set(a) == {"secret_id", "accessor", "granted", "actor_id", "reader_id"} for a in h.audit
    )  # ids and labels, no name or value


def test_the_access_record_names_the_caller_not_the_secrets_owner(h):
    owner = uuid.uuid4()
    secret = _secret()
    secret.owner_id = owner
    h.hold(secret)
    assert h.cicd(ref()).status_code == 200
    assert [(a["actor_id"], a["reader_id"]) for a in h.audit] == [(str(owner), str(USER))]


def test_a_refused_read_of_an_existing_secret_is_recorded_as_a_failure(h):
    h.hold(_secret(tags=[]))
    h.cicd(ref())
    assert [a["granted"] for a in h.audit] == [False]


def test_the_refusal_text_is_fixed(h):
    h.hold(_secret(active=False))
    assert h.cicd(ref()).json() == {"detail": "Forbidden"}


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Integration-Credentials": json.dumps(CICD_JSON)},
        {"X-Integration-Token": "t", "X-Integration-Api-Key": "k", "X-Integration-Api-Secret": "s"},
    ],
)
def test_raw_credential_headers_are_no_longer_accepted(h, headers):
    assert h.cicd(headers).status_code == 403
    assert h.cloud(headers).status_code == 403
    assert h.created == []


def test_body_credentials_on_test_connection_are_rejected(h):
    h.hold(_secret(KIND_CICD))
    body = {"provider": "jenkins", "base_url": "http://ci.invalid", "credentials": CICD_JSON}
    assert h.client.post("/cicd/test-connection", json=body, headers=ref()).status_code == 422
    cloud_body = {"provider": "aws", "api_key": "k", "api_secret": "s", "token": "t"}
    h.hold(_secret(KIND_CLOUD), name="cloud-creds")
    assert h.client.post("/cloud/test-connection", json=cloud_body, headers=ref("cloud-creds")).status_code == 422
    assert h.created == []


class RecordingHttp:
    """Stands in for the shared HTTP client at the one call the Jenkins job list makes."""

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    async def get_json(self, url, *, auth, guard_egress):
        self.sent.append((url, auth.password))
        return {"jobs": []}


@pytest.fixture
def wire(h, monkeypatch):
    """The real integration behind the real route; only the HTTP client is recorded."""
    http = RecordingHttp()
    monkeypatch.setattr(cicd_integration, "get_http_client", lambda: http)
    monkeypatch.setattr(integration_cicd, "_create_integration", REAL_CICD)
    h.hold(_secret(KIND_CICD))
    return http


def test_the_stored_value_reaches_the_bound_host_and_no_other(h, wire):
    refused = h.cicd(ref(), base_url="https://other.invalid")
    assert (refused.status_code, refused.json()) == (403, {"detail": "Forbidden"})
    assert wire.sent == []

    assert h.cicd(ref(), base_url=f"https://{HOST}").status_code == 200
    assert wire.sent == [(f"https://{HOST}/api/json?tree=jobs[name,url,color]", "p")]


def test_a_secret_that_names_no_host_is_403_and_says_what_to_set(h, wire):
    h.coordinator.stored = CICD_JSON
    refused = h.cicd(ref())
    assert (refused.status_code, refused.json()) == (403, {"detail": ref_module.HOST_NOT_SET})
    assert wire.sent == []


@pytest.mark.parametrize(
    "method, path, kwargs",
    [
        ("post", "/cicd/test-connection", {"json": {"provider": "jenkins", "base_url": "https://other.invalid"}}),
        ("get", "/cicd/jenkins/pipelines", {}),
        ("get", "/cicd/jenkins/pipelines/1/status", {"params": {"job_name": "j"}}),
        ("post", "/cicd/jenkins/pipelines/j/trigger", {"json": {"confirm": True}}),
        ("get", "/cicd/jenkins/pipelines/1/logs", {"params": {"job_name": "j"}}),
    ],
)
def test_every_cicd_route_refuses_an_unbound_host_before_building_the_integration(h, method, path, kwargs):
    h.hold(_secret(KIND_CICD))
    if "provider" not in kwargs.get("json", {}):
        kwargs = {**kwargs, "params": {**kwargs.get("params", {}), "base_url": "https://other.invalid"}}
    assert h.client.request(method, path, headers=ref(), **kwargs).status_code == 403
    assert h.created == []


@pytest.mark.parametrize(
    "allowed_host, url",
    [
        ("ci.invalid", "https://ci.invalid/base"),
        ("ci.invalid", "https://CI.Invalid."),
        ("https://ci.invalid", "https://ci.invalid"),
        ("http://ci.invalid", "http://ci.invalid:80"),
        ("http://ci.invalid:8080", "http://ci.invalid:8080"),
        ("CI.invalid.", "https://ci.invalid:443"),
        ("ci.invalid:8443", "https://ci.invalid:8443"),
        ("b\u00fccher.invalid", "https://xn--bcher-kva.invalid"),
    ],
)
def test_the_same_host_is_bound(allowed_host, url):
    assert ref_module.host_is_bound(allowed_host, url)


@pytest.mark.parametrize(
    "allowed_host, url",
    [
        ("ci.invalid", "https://ci.invalid.other.invalid"),
        ("ci.invalid", "https://sub.ci.invalid"),
        ("ci.invalid", "https://ci.invalid:8443"),
        ("ci.invalid:8443", "https://ci.invalid"),
        ("ci.invalid", "https://ci.invalid@other.invalid"),
        ("ci.invalid", "https://user@ci.invalid"),
        ("ci.invalid", "https://other.invalid#@ci.invalid"),
        ("ci.invalid", "https://other.invalid\\@ci.invalid"),
        ("ci.invalid", "ftp://ci.invalid"),
        ("ci.invalid", "ci.invalid"),
        ("ci.invalid", "https:"),
        ("ci.invalid", "http://ci.invalid"),
        ("ci.invalid:8443", "http://ci.invalid:8443"),
        ("ci.invalid:443", "http://ci.invalid:443"),
        ("https://ci.invalid", "http://ci.invalid"),
        ("http://ci.invalid", "https://ci.invalid"),
        ("ftp://ci.invalid", "ftp://ci.invalid"),
        ("//ci.invalid", "https://ci.invalid"),
        ("ci.invalid/path", "https://ci.invalid"),
        ("ci.invalid:port", "https://ci.invalid"),
    ],
)
def test_anything_else_is_not_bound(allowed_host, url):
    assert not ref_module.host_is_bound(allowed_host, url)


def test_circleci_without_a_base_url_is_bound_to_the_public_service(h):
    h.coordinator.stored = {"circle_token": "t", ref_module.ALLOWED_HOST_FIELD: "circleci.com"}
    h.hold(_secret(KIND_CICD))
    assert h.cicd(ref(), base_url="", provider="circleci").status_code == 200

    h.coordinator.stored = {**h.coordinator.stored, ref_module.ALLOWED_HOST_FIELD: HOST}
    assert h.cicd(ref(), base_url="", provider="circleci").status_code == 403


@pytest.mark.parametrize("region", ["other.invalid/", "other.invalid#", "a.b", "", 7])
def test_an_aws_region_that_is_not_one_label_is_refused_before_any_request(h, monkeypatch, region):
    monkeypatch.setattr(integration_cloud, "_create_integration", REAL_CLOUD)
    h.coordinator.stored = CLOUD_JSON
    h.hold(_secret(KIND_CLOUD))
    body = {"provider": "aws", "extra": {"region": region}}
    assert h.client.post("/cloud/test-connection", json=body, headers=ref()).status_code == 400


def test_an_ordinary_aws_region_is_accepted():
    integration = REAL_CLOUD("aws", {"api_key": "k"}, {"region": "eu-west-1"})
    assert integration.region == "eu-west-1"


def test_the_refusal_log_names_the_secret_and_the_caller_only(h, monkeypatch):
    lines: list[str] = []

    class Log:
        def warning(self, message, *args):
            lines.append(message % args)

    monkeypatch.setattr(ref_module, "logger", Log())
    secret = h.hold(_secret(KIND_CICD))
    assert h.cicd(ref(), base_url="https://other.invalid").status_code == 403
    assert len(lines) == 1 and str(secret.id) in lines[0] and str(USER) in lines[0]
    assert HOST not in lines[0] and "other.invalid" not in lines[0]


@pytest.mark.parametrize("named, status_code", [("azure", 400), ("aws", 200), (None, 200)])
def test_a_cloud_secret_that_names_a_provider_serves_only_that_one(h, monkeypatch, named, status_code):
    async def no_request(self, action, params):
        return {}

    monkeypatch.setattr(integration_cloud, "_create_integration", REAL_CLOUD)
    monkeypatch.setattr(cloud_integration.AWSIntegration, "execute_action", no_request)
    h.coordinator.stored = {**CLOUD_JSON, **({"provider": named} if named else {})}
    h.hold(_secret(KIND_CLOUD))
    assert h.cloud(ref()).status_code == status_code


def test_only_the_resolver_reads_the_stored_value():
    """Everyone else gets credentials through ``HostBoundCredentials.for_target`` (#23177)."""
    backend = Path(__file__).resolve().parents[2]
    home = "api/integration_credential_ref.py"
    users = ("integration_credential_ref", "CicdCredentials", "HostBoundCredentials")
    found, seen_home = [], False
    for path in backend.rglob("*.py"):
        name = path.relative_to(backend).as_posix()
        if is_test_filename(name) or "/tests/" in f"/{name}":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if name == home:
            seen_home = True
        elif re.search(r"\bread_credential_ref\b", text):
            found.append(name)
        elif any(user in text for user in users) and re.search(r"\b_stored\b", text):
            found.append(name)
    assert seen_home and found == []
