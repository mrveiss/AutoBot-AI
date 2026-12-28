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

import pytest

from security.enterprise.policy_enforcement_mode import PolicyEnforcementMode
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
@pytest.mark.parametrize("word", ["enforce", "warn", "monitor"])
def test_an_access_mode_is_not_compared_with_a_policy_word(compare, word) -> None:
    for left, right in ((EnforcementMode.ENFORCED, word), (word, EnforcementMode.ENFORCED)):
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
