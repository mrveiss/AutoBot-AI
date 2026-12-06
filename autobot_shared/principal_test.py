# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The canonical principal resolver and its 401 guard (#13688, #21655)."""

import pytest
from fastapi import HTTPException

from autobot_shared.principal import (
    require_audit_actor_id,
    require_principal_id,
    resolve_audit_actor_id,
    resolve_principal_id,
)


@pytest.mark.parametrize(
    "user, expected",
    [
        ({"id": "a", "user_id": "b", "sub": "c"}, "a"),
        ({"user_id": "b", "sub": "c"}, "b"),
        ({"sub": "c"}, "c"),
        ({"user_id": "", "sub": "c"}, "c"),
    ],
)
def test_resolve_follows_the_claim_order(user, expected):
    assert resolve_principal_id(user) == expected


@pytest.mark.parametrize("user", [None, {}, {"username": "alice"}, {"user_id": "", "sub": ""}])
def test_require_refuses_a_caller_without_identity(user):
    """A username is mutable and never an owner, and an empty claim is no claim: both get a 401."""
    assert resolve_principal_id(user) is None
    with pytest.raises(HTTPException) as exc:
        require_principal_id(user)
    assert exc.value.status_code == 401


def test_require_returns_the_same_id_the_resolver_does():
    user = {"user_id": "u-1", "sub": "s-1", "username": "alice"}
    assert require_principal_id(user) == resolve_principal_id(user) == "u-1"


_SERVICE = {"username": "service:slm-x", "role": "service", "service": True}


@pytest.mark.parametrize(
    "user, expected",
    [
        ({"id": "a", "username": "u"}, "a"),
        ({"sub": "c", "username": "u"}, "c"),
        (_SERVICE, "service:slm-x"),
        ({**_SERVICE, "user_id": "u-1"}, "u-1"),  # a human id wins over the service name (merge-base order)
        ({"username": "service:slm-x", "service": False}, None),
        ({"username": "admin"}, None),
        ({"service": True}, None),
        (None, None),
    ],
)
def test_actor_is_the_id_or_the_admitted_service_name_never_a_username(user, expected):
    """#22222: the audit actor; a service is not a user, so ``resolve_principal_id`` still ignores it."""
    assert resolve_audit_actor_id(user) == expected


def test_a_service_has_no_owner_scope_but_has_an_actor():
    assert resolve_principal_id(_SERVICE) is None
    assert require_audit_actor_id(_SERVICE) == "service:slm-x"


def test_require_audit_actor_id_gives_a_service_with_a_user_id_the_user_id():
    """Merge-base precedence: ``resolve_principal_id`` first, the service name only when there is none."""
    assert require_audit_actor_id({**_SERVICE, "user_id": "u-1"}) == "u-1"
    assert require_audit_actor_id(_SERVICE) == "service:slm-x"


def test_require_audit_actor_id_refuses_a_username_only_caller():
    with pytest.raises(HTTPException) as refused:
        require_audit_actor_id({"username": "admin"})
    assert refused.value.status_code == 401


_DEVICE = {"username": "device:d-9", "user_id": "u-123", "role": "device", "auth_method": "device_jwt"}
_RUN = {"username": "run:r-1", "role": "run_jwt", "auth_method": "run_jwt"}


def test_a_device_principal_is_the_device_not_its_owner():
    assert resolve_audit_actor_id(_DEVICE) == "device:d-9"


def test_a_run_principal_is_the_run():
    assert resolve_audit_actor_id(_RUN) == "run:r-1"


def test_a_human_with_a_stray_auth_method_is_unaffected():
    human = {"user_id": "u-1", "username": "alice", "auth_method": "jwt"}
    assert resolve_audit_actor_id(human) == "u-1"


@pytest.mark.parametrize("principal", [_RUN, {k: v for k, v in _DEVICE.items() if k != "user_id"}])
def test_require_audit_actor_id_still_refuses_run_and_device_principals(principal):
    """The display mapping must never widen what the gating resolver admits."""
    with pytest.raises(HTTPException) as refused:
        require_audit_actor_id(principal)
    assert refused.value.status_code == 401
