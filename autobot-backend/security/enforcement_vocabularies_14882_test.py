# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two enforcement vocabularies cannot be mixed up in silence (#14882).

``ENFORCE`` and ``ENFORCED`` differ by one letter. Compared with each other they were simply unequal, and for an
enforcement control "unequal" means "do not enforce".
"""

from __future__ import annotations

import json
import operator
import pickle
from types import SimpleNamespace

import pytest

from security.enterprise.policy_enforcement_mode import PolicyEnforcementMode
from security.enterprise.security_policy_manager import SecurityPolicyManager
from services import feature_flags
from services.feature_flags import EnforcementMode

_COMPARISONS = [operator.eq, operator.ne]


@pytest.mark.parametrize("compare", _COMPARISONS)
@pytest.mark.parametrize("policy", list(PolicyEnforcementMode))
@pytest.mark.parametrize("mode", list(EnforcementMode))
def test_a_mode_of_one_kind_is_never_compared_with_the_other(compare, policy, mode) -> None:
    for left, right in ((policy, mode), (mode, policy)):
        with pytest.raises(TypeError, match="cannot be compared"):
            compare(left, right)


@pytest.mark.parametrize("compare", _COMPARISONS)
def test_a_policy_mode_is_not_compared_with_a_string(compare) -> None:
    for left, right in ((PolicyEnforcementMode.ENFORCE, "enforce"), ("enforced", PolicyEnforcementMode.ENFORCE)):
        with pytest.raises(TypeError, match="cannot be compared"):
            compare(left, right)


@pytest.mark.parametrize("compare", _COMPARISONS)
@pytest.mark.parametrize("mode", list(EnforcementMode))
@pytest.mark.parametrize("word", ["enforce", "warn", "monitor"])
def test_an_access_mode_is_not_compared_with_a_policy_word(compare, mode, word) -> None:
    for left, right in ((mode, word), (word, mode)):
        with pytest.raises(TypeError, match="cannot be compared"):
            compare(left, right)


def test_the_refused_words_are_those_of_the_policy_modes() -> None:
    """A mode added to the policy side is refused here as well, or this fails."""
    own = {mode.value for mode in EnforcementMode}
    assert feature_flags._SECURITY_POLICY_WORDS == {mode.value for mode in PolicyEnforcementMode} - own


def test_an_access_mode_still_behaves_like_its_string() -> None:
    mode = EnforcementMode.ENFORCED
    assert mode == "enforced" and "enforced" == mode and mode != "disabled" and "disabled" != mode
    assert mode == EnforcementMode("enforced") and mode != EnforcementMode.LOG_ONLY
    assert mode in ("disabled", "enforced") and {mode: 1}["enforced"] == 1
    assert mode != None and not mode == 7  # noqa: E711
    assert json.dumps({"mode": mode}) == '{"mode": "enforced"}' and pickle.loads(pickle.dumps(mode)) is mode


def test_a_policy_mode_still_works_as_a_member_and_a_key() -> None:
    mode = PolicyEnforcementMode("warn")
    assert mode == PolicyEnforcementMode.WARN and mode != PolicyEnforcementMode.MONITOR
    assert {member: member.value for member in PolicyEnforcementMode}[mode] == "warn"
    assert mode != None and pickle.loads(pickle.dumps(mode)) is mode  # noqa: E711


@pytest.mark.parametrize("mode", [*EnforcementMode, "enforced", None])
def test_an_unknown_mode_never_reads_as_allowed(mode) -> None:
    """It used to match no action, which left the answer at "allowed"."""
    manager = SecurityPolicyManager.__new__(SecurityPolicyManager)
    result = {"allowed": True, "violations": [], "warnings": []}
    with pytest.raises(ValueError):
        manager._apply_enforcement_mode(result, SimpleNamespace(enforcement_mode=mode), object())


@pytest.mark.parametrize("mode", [*EnforcementMode, "enforced"])
def test_an_update_with_an_unknown_mode_changes_nothing(mode) -> None:
    manager = SecurityPolicyManager.__new__(SecurityPolicyManager)
    before = {"version": "1.0", "name": "old", "enforcement_mode": PolicyEnforcementMode.WARN}
    policy = SimpleNamespace(**before)
    manager.policies = {"p": policy}
    with pytest.raises(ValueError):
        manager.update_policy("p", {"name": "new", "enforcement_mode": mode}, "someone")
    assert vars(policy) == before


def test_a_stored_policy_that_cannot_be_read_does_not_keep_the_others_out(tmp_path, monkeypatch) -> None:
    """One failure used to end the loading, and what had not been read yet was not enforced."""
    good = {
        "name": "n", "description": "d", "policy_type": "access_control", "status": "active", "rules": [],
        "metadata": {}, "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
        "version": "1.0", "author": "a", "approval_required": True,
    }  # fmt: skip
    unknown_mode = [("a", "a", "enforced"), ("c", "c", "enforced")]
    unusable_id = [("list", [], "enforce"), ("number", 7, "enforce"), ("none", None, "enforce")]
    for name, policy_id, mode in (*unknown_mode, *unusable_id, ("b", "b", "enforce"), ("z", "z", "warn")):
        stored = {**good, "policy_id": policy_id, "enforcement_mode": mode}
        (tmp_path / f"{name}.json").write_text(json.dumps(stored), encoding="utf-8")
    manager = SecurityPolicyManager.__new__(SecurityPolicyManager)
    manager.policies_path, manager.policies = tmp_path, {}
    monkeypatch.setattr(manager, "_update_policy_statistics", lambda: None)
    manager._load_policies()
    assert {key: policy.enforcement_mode.value for key, policy in manager.policies.items()} == {
        "b": "enforce",
        "z": "warn",
    }
