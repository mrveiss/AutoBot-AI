# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rules beside the redaction concept census: the ``__all__`` exemption and the exact header lists (#18169).

``ssrf_guard`` (headers dropped on a cross-origin redirect) and ``http_client_mcp`` (headers the client
refuses to send) keep EXACT header lists by design: a pattern would also strip ``idempotency-key``. Exact
does not mean free to drift: every header in them must still be a credential to the canonical matcher.
"""

from __future__ import annotations

from typing import Dict

import pytest
from repo_tests._paths import repo_root
from repo_tests._redaction_export_lists import string_collection_assigned_to
from repo_tests.redaction_concept_census_test import _VOCABULARY_BASELINE, declares_key_name_vocabulary

from autobot_shared.secret_redaction import MatchPolicy, is_credential_field
from tools.lint import _parse_cache as parse_cache

REPO_ROOT = repo_root()

_EXACT_HEADER_LISTS = (
    ("autobot_shared/security/ssrf_guard.py", "_CREDENTIAL_HEADERS"),
    ("autobot-backend/api/http_client_mcp.py", "BLOCKED_HEADERS"),
)

#: Headers an exact list carries that the canonical matcher does NOT call a credential, each with the reason.
#: Widening ``BROAD_ONLY_STEMS`` for one would over-mask (``request``/``client`` are everywhere). Entries may
#: only be REMOVED; ``test_exact_only_headers_are_still_unmatched`` fails when one starts matching.
_EXACT_ONLY_HEADERS: Dict[str, str] = {
    "x-ms-client-request-id": "an Azure request-correlation id sent with credentials, dropped as a precaution",
}

_PLANTED_COMPATIBLE_HEADERS = """
_EXACT = ["authorization"]
"""

_PLANTED_INCOMPATIBLE_HEADERS = """
_EXACT = ["authorization", "content-type"]
"""

_PLANTED_EXPORT_LIST = """
__all__ = ["load_user_provider_credentials", "inject_user_credentials", "inject_runtime_credentials"]
"""

_PLANTED_REAL_VOCABULARY = """
_HIDE = frozenset(["password", "secret", "key", "token"])
"""


def _header_cases():
    for rel, name in _EXACT_HEADER_LISTS:
        tree = parse_cache.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        for header in sorted(string_collection_assigned_to(tree, name)):
            yield pytest.param(rel, header, id=f"{rel.rsplit('/', 1)[-1]}:{header}")


def _incompatible_headers(source: str, name: str) -> list:
    """Headers a planted list carries that neither the matcher nor ``_EXACT_ONLY_HEADERS`` accounts for."""
    found = string_collection_assigned_to(parse_cache.parse(source), name)
    return sorted(h for h in found if h not in _EXACT_ONLY_HEADERS and not is_credential_field(h, MatchPolicy.BROAD))


def test_a_list_of_credential_headers_is_compatible() -> None:
    assert _incompatible_headers(_PLANTED_COMPATIBLE_HEADERS, "_EXACT") == []


def test_a_list_with_a_non_credential_header_is_incompatible() -> None:
    assert _incompatible_headers(_PLANTED_INCOMPATIBLE_HEADERS, "_EXACT") == ["content-type"]


def test_every_exact_only_header_is_listed_by_an_exact_list() -> None:
    """A stale exemption (a header no list carries any more) is dead weight that hides drift."""
    discovered = {param.values[1] for param in _header_cases()}
    assert not set(_EXACT_ONLY_HEADERS) - discovered, "stale _EXACT_ONLY_HEADERS entries: drop them"


# Exact-only headers are not parametrized here: test_exact_only_headers_are_still_unmatched pins them instead.
@pytest.mark.parametrize("rel,header", [p for p in _header_cases() if p.values[1] not in _EXACT_ONLY_HEADERS])
def test_every_exact_header_is_a_credential_to_the_canonical_matcher(rel: str, header: str) -> None:
    assert is_credential_field(header, MatchPolicy.BROAD), (
        f"{rel} lists {header!r}, which the canonical BROAD matcher does not call a credential. Add its stem "
        "to BROAD_ONLY_STEMS (widening only) or record it in _EXACT_ONLY_HEADERS with a reason."
    )


@pytest.mark.parametrize("header", sorted(_EXACT_ONLY_HEADERS))
def test_exact_only_headers_are_still_unmatched(header: str) -> None:
    assert not is_credential_field(header, MatchPolicy.BROAD), f"{header!r} matches now: drop it from the table"


def test_exact_header_lists_were_actually_read() -> None:
    """A parser's zero is a claim about the parser: EACH list must yield headers (no magic floor to drift)."""
    seen = {param.values[0] for param in _header_cases()}
    assert seen == {rel for rel, _ in _EXACT_HEADER_LISTS}


def test_an_all_export_list_is_not_key_names() -> None:
    assert declares_key_name_vocabulary(_PLANTED_EXPORT_LIST) is False


def test_an_all_list_does_not_hide_a_real_vocabulary_beside_it() -> None:
    assert declares_key_name_vocabulary(_PLANTED_EXPORT_LIST + _PLANTED_REAL_VOCABULARY) is True


def test_every_baseline_entry_states_its_verdict() -> None:
    """A baseline entry without a reason is an exemption nobody read."""
    assert all(len(reason.split()) >= 4 for reason in _VOCABULARY_BASELINE.values())
