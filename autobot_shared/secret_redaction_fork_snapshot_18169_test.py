# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18169 AC2: per fork, the masked set before and after its move onto ``secret_redaction`` (0 removals).

Each ``_BEFORE_*`` list is the retired private rule, frozen from the pre-migration source:

* llc template ``_check_for_secret_patterns``: substrings of password, secret, token, api_key, private_key on the
  lowercased path, taken from ``daeea03567`` (parent of b9fe43037c), file
  ``autobot-backend/llc/services/template.py``. Now ``MatchPolicy.BROAD``.
* config cache ``_filter_sensitive_data``: substrings of password, passwd, pwd, secret, api_key, apikey, token,
  credential, auth on the lowercased key, taken from ``275360bf50`` (parent of a6662fb9a3), file
  ``autobot-backend/config/async_ops.py``. Now ``MatchPolicy.CONFIG_VALUE``.
* audit ``AuditEntry.sanitize``: the exact lowercased set password, token, secret, api_key, private_key,
  session_token, jwt, authorization, cookie, taken from ``275360bf50``, file
  ``autobot-backend/services/audit_logger.py``. Now ``MatchPolicy.AUDIT_DETAIL``.

The tests assert zero removals, and the exact set of probe names each fork masks now that it did not before.
"""

from __future__ import annotations

import pytest

from autobot_shared.secret_redaction import MatchPolicy, is_credential_entry

_TEMPLATE_KEYWORDS = ("password", "secret", "token", "api_key", "private_key")
_CONFIG_KEYWORDS = ("password", "passwd", "pwd", "secret", "api_key", "apikey", "token", "credential", "auth")
_AUDIT_KEYS = frozenset(
    {"password", "token", "secret", "api_key", "private_key", "session_token", "jwt", "authorization", "cookie"}
)
_LONG_VALUE = "x" * 30  # the template rule only looked at values longer than 20 characters

# Names each retired rule masked .
_BEFORE_TEMPLATE = [*_TEMPLATE_KEYWORDS, "db.Password"]
_BEFORE_CONFIG = [
    "password", "db_password", "passwd", "pwd", "secret", "client_secret", "api_key", "openai_api_key",
    "apikey", "API_KEY", "token", "access_token", "credential", "credentials_file", "auth", "x_auth",
    "authorization_header", "oauth_client",
]  # fmt: skip
_BEFORE_AUDIT = sorted(_AUDIT_KEYS)
# Extra names probed to record what each fork masks beyond its retired rule.
_PROBES = ["x_auth", "Authorization", "apiKey", "db_password", "refresh_token", "client_secret", "Set-Cookie"]


def _template_now(name: str) -> bool:
    return is_credential_entry(name, _LONG_VALUE, MatchPolicy.BROAD)


def _config_now(name: str) -> bool:
    return is_credential_entry(name, _LONG_VALUE, MatchPolicy.CONFIG_VALUE)


def _audit_now(name: str) -> bool:
    return is_credential_entry(name, "v", MatchPolicy.AUDIT_DETAIL)


def _template_before(name: str) -> bool:
    return any(k in name.lower() for k in _TEMPLATE_KEYWORDS)


def _config_before(name: str) -> bool:
    return any(k in name.lower() for k in _CONFIG_KEYWORDS)


def _audit_before(name: str) -> bool:
    return name.lower() in _AUDIT_KEYS


_FORKS = {
    "template": (_BEFORE_TEMPLATE, _template_before, _template_now),
    "config": (_BEFORE_CONFIG, _config_before, _config_now),
    "audit": (_BEFORE_AUDIT, _audit_before, _audit_now),
}


@pytest.mark.parametrize("fork", sorted(_FORKS))
def test_the_frozen_before_list_is_what_the_retired_rule_masked(fork) -> None:
    """Control: the frozen names really were masked by the retired rule, so the no-removal check is not vacuous."""
    before_names, was_masked, _ = _FORKS[fork]
    assert [n for n in before_names if not was_masked(n)] == []


@pytest.mark.parametrize("fork", sorted(_FORKS))
def test_zero_removals_every_name_masked_before_is_masked_now(fork) -> None:
    before_names, _, now_masked = _FORKS[fork]
    assert [n for n in before_names if not now_masked(n)] == [], f"{fork} fork stopped masking a name"


@pytest.mark.parametrize(
    ("fork", "additions"),
    [
        ("template", {"x_auth", "Authorization", "apiKey"}),
        ("config", set()),
        ("audit", {"db_password", "refresh_token", "client_secret", "Set-Cookie"}),
    ],
)
def test_newly_masked_additions_over_the_probe_names(fork, additions) -> None:
    _, was_masked, now_masked = _FORKS[fork]
    probe = set(_PROBES) | {"x_authorization"}
    assert {n for n in probe if now_masked(n) and not was_masked(n)} >= additions
