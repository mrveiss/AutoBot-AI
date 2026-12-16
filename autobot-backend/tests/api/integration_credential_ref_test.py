# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``X-Credential-Ref`` names the vault secret behind a CI/CD or cloud call (#22637, #13643 AC1).

Route-level runtime tests: the real routers, the real resolver, with the secrets store stubbed at its
edge (secret lookup, coordinator read, audit emit).
"""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import integration_cicd, integration_cloud
from api import integration_credential_ref as ref_module
from api.envelope_secrets import get_coordinator, principal
from api.integration_credential_headers import HEADER_CREDENTIAL_REF, INTEGRATION_SCOPE_PREFIX, KIND_CICD, KIND_CLOUD
from auth_middleware import check_admin_permission
from llc.deps import get_session
from models.secret import Secret
from services.envelope_secrets_service import SecretAccessError
from services.secrets_authz import PrincipalFacts

USER = uuid.uuid4()
MY_COMPANY = "company-mine"
OTHER_COMPANY = "company-other"
REF = "ci-credentials"
CICD_JSON = {"username": "u", "password": "p"}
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
        self.coordinator = FakeCoordinator(CICD_JSON)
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

    def cicd(self, headers=None, **kw):
        return self.client.get(
            "/cicd/jenkins/pipelines", params={"base_url": "http://ci.invalid"}, headers=headers, **kw
        )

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
