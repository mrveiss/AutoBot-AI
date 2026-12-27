# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who is refused when one ``owns`` entry is claimed twice (#23843)."""

import pytest
from pydantic import ValidationError

from autobot_shared.plugin_sdk.base import PluginManifest
from autobot_shared.plugin_sdk.package_claims import claim_refusals

SHARED = {"routes": ["/shared"]}


def _manifest(name: str, **fields) -> PluginManifest:
    base = {"name": name, "version": "1.0.0", "display_name": name, "description": name, "author": "mrveiss"}
    return PluginManifest(**{**base, "entry_point": f"{name}.main", **fields})


def _refused(*manifests: PluginManifest, enabled=None) -> dict:
    return claim_refusals(list(manifests), enabled or {m.name for m in manifests}, {})


@pytest.mark.parametrize("order", [("one", "two"), ("two", "one")])
def test_both_claimants_are_refused_whichever_is_found_first(order) -> None:
    refused = _refused(*[_manifest(name, owns=SHARED) for name in order])

    assert refused == {
        "one": "claims the routes entry '/shared', also claimed by 'two'",
        "two": "claims the routes entry '/shared', also claimed by 'one'",
    }


def test_a_package_that_needs_a_refused_claimant_is_held_back() -> None:
    refused = _refused(
        _manifest("one", owns=SHARED), _manifest("two", owns=SHARED), _manifest("user", dependencies=["one"])
    )

    assert refused["user"].startswith("needs 'one', which is refused: claims the routes entry")


@pytest.mark.parametrize("other", [{"extends": "ghost"}, {"base_version": "9.0"}, {"dependencies": ["not-enabled"]}])
def test_a_claimant_that_cannot_run_for_another_reason_knocks_nobody_out(other) -> None:
    manifests = [_manifest("healthy", owns=SHARED), _manifest("broken", owns=SHARED, **other)]

    assert _refused(*manifests, _manifest("not-enabled"), enabled={"healthy", "broken"}) == {}


def test_a_claimant_that_is_not_enabled_takes_no_part() -> None:
    assert _refused(_manifest("one", owns=SHARED), _manifest("two", owns=SHARED), enabled={"one"}) == {}


def test_a_claimant_that_falls_with_its_parent_knocks_nobody_out() -> None:
    refused = _refused(
        _manifest("one", owns={"pages": ["home"]}),
        _manifest("two", owns={"pages": ["home"]}),
        _manifest("child", extends="one", owns=SHARED),
        _manifest("healthy", owns=SHARED),
    )

    assert sorted(refused) == ["child", "one", "two"]


def test_claims_that_only_wait_on_each_other_are_all_refused() -> None:
    refused = _refused(
        _manifest("a", owns={"pages": ["p"]}),
        _manifest("b", owns={"pages": ["q"]}),
        _manifest("under-a", extends="a", owns={"pages": ["q"]}),
        _manifest("under-b", extends="b", owns={"pages": ["p"]}),
    )

    assert sorted(refused) == ["a", "b", "under-a", "under-b"]


def test_the_same_text_in_two_kinds_is_not_a_conflict() -> None:
    assert _refused(_manifest("one", owns={"routes": ["x"]}), _manifest("two", owns={"pages": ["x"]})) == {}


def test_entries_are_compared_trimmed() -> None:
    refused = _refused(_manifest("one", owns={"routes": [" /shared "]}), _manifest("two", owns=SHARED))

    assert sorted(refused) == ["one", "two"]


@pytest.mark.parametrize("entries", [[""], ["  "], ["/a", " /a"]])
def test_a_blank_or_repeated_entry_is_not_a_valid_manifest(entries) -> None:
    with pytest.raises(ValidationError):
        _manifest("one", owns={"routes": entries})


def test_a_healthy_package_is_not_refused_for_a_rival_that_falls_with_a_waiting_cycle() -> None:
    refused = _refused(
        _manifest("a", owns={"pages": ["p"]}),
        _manifest("b", owns={"pages": ["q"]}),
        _manifest("under-a", extends="a", owns={"pages": ["q"]}),
        _manifest("under-b", extends="b", owns={"pages": ["p"]}),
        _manifest("rival", extends="a", owns=SHARED),
        _manifest("healthy", owns=SHARED),
    )

    assert sorted(refused) == ["a", "b", "rival", "under-a", "under-b"]
