# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Regression tests for AWS credential resolution in the Bedrock provider (#15023).

The prior fix removed the ``SecretsService`` lookup entirely in a formatting
auto-fix commit (``d470c47c09``) with nothing exercising that path, so it went
unnoticed. These tests drive the real ``_resolve_credentials()`` path -- only
``get_secrets_service`` (and ``logger``, to assert on warnings) is replaced,
never ``_resolve_credentials`` itself -- and assert on the *specific* call the
vault must receive and the *specific* values it must win over the environment.
A permissive mock that accepts any call would not have caught the regression.

Credentials are patched directly into ``BedrockProvider``'s own module
globals (rather than a separately re-imported module reference), since this
tree's test collection can bind two distinct module objects for the same
dotted path -- patching the wrong one would silently no-op.
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

import pytest

from autobot_shared.fake_credentials import aws_access_key_id
from llm_shared.providers.bedrock import BedrockProvider
from llm_shared.providers.bedrock_credentials import (
    _AWS_REGION_PATTERN,
    BEDROCK_ACCESSED_BY,
    BEDROCK_VAULT_ENTRY_NAME,
    BEDROCK_VAULT_ENTRY_TYPE,
    validate_credential_pair,
)
from services.secrets_audit_store import (
    REASON_LOOKUP_ERROR,
    REASON_MALFORMED_VALUE,
    REASON_TYPE_MISMATCH,
)

#: Credential resolution spans two modules since #15023: the vault lookup lives in
#: ``bedrock_credentials`` and the settings/env fallback in ``bedrock``. Reaching them
#: through the bound functions keeps the patch targets correct if either moves again.
_VAULT_GLOBALS = BedrockProvider._load_credentials_from_vault.__globals__
_PROVIDER_GLOBALS = BedrockProvider._resolve_credentials.__globals__

#: Format-valid stand-ins for the vault/env credential pairs below -- shaped to pass
#: validate_credential_pair() (AKIA/ASIA + 16 alnum access key, 40-char base64 secret)
#: so these fixtures exercise credential *resolution* without tripping the *format*
#: validation restored by #15080. Distinct per source so priority-order assertions
#: still tell vault and env values apart.
_WELL_FORMED_VAULT_ACCESS_KEY_ID = aws_access_key_id(body="V" * 16)
_WELL_FORMED_VAULT_SECRET_ACCESS_KEY = "V" * 40
_WELL_FORMED_ENV_ACCESS_KEY_ID = aws_access_key_id("ASIA", "E" * 16)  # STS prefix avoids the AKIA warning below
_WELL_FORMED_ENV_SECRET_ACCESS_KEY = "E" * 40


def _vault_returning(value_json: str | None, secret_type: str = BEDROCK_VAULT_ENTRY_TYPE) -> MagicMock:
    """A ``get_secrets_service()`` stand-in whose ``get_secret`` returns *value_json*."""
    service = MagicMock()
    if value_json is None:
        service.get_secret.return_value = None
    else:
        service.get_secret.return_value = {"id": "sec-1", "secret_type": secret_type, "value": value_json}
    return service


@pytest.fixture(autouse=True)
def _clear_aws_env(monkeypatch):
    """Every test starts with a clean AWS credential environment."""
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(var, raising=False)


def _patch_vault(monkeypatch, vault) -> None:
    monkeypatch.setitem(_VAULT_GLOBALS, "get_secrets_service", lambda: vault)


def _patch_warning(monkeypatch) -> MagicMock:
    """One mock collecting warnings from BOTH credential modules.

    A single resolve can warn twice from two different modules -- the vault
    lookup failing and the plain-text fallback being used. Patching only one
    would silently halve every call_count assertion below.
    """
    warning_mock = MagicMock()
    for module_globals in (_VAULT_GLOBALS, _PROVIDER_GLOBALS):
        monkeypatch.setitem(module_globals, "logger", MagicMock(warning=warning_mock, info=MagicMock()))
    return warning_mock


def test_resolve_credentials_consults_secrets_service_first(monkeypatch):
    """SecretsService is consulted, with the exact call the vault reader must make."""
    vault = _vault_returning(
        '{"aws_access_key_id": "%s", '
        '"aws_secret_access_key": "%s", "region": "eu-west-1"}'
        % (_WELL_FORMED_VAULT_ACCESS_KEY_ID, _WELL_FORMED_VAULT_SECRET_ACCESS_KEY)
    )
    _patch_vault(monkeypatch, vault)
    # Set env vars too, to prove the vault wins priority rather than merely
    # being the only source available.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _WELL_FORMED_ENV_ACCESS_KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _WELL_FORMED_ENV_SECRET_ACCESS_KEY)

    provider = BedrockProvider(settings={})
    access_key, secret_key, region = provider._resolve_credentials()

    assert (access_key, secret_key, region) == (
        _WELL_FORMED_VAULT_ACCESS_KEY_ID,
        _WELL_FORMED_VAULT_SECRET_ACCESS_KEY,
        "eu-west-1",
    )
    vault.get_secret.assert_called_once_with(
        name=BEDROCK_VAULT_ENTRY_NAME,
        scope="general",
        include_value=True,
        accessed_by=BEDROCK_ACCESSED_BY,
    )


def test_resolve_credentials_falls_back_to_env_and_logs_warning(monkeypatch):
    """Vault not configured -> env fallback is used AND a warning names the source."""
    _patch_vault(monkeypatch, _vault_returning(None))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _WELL_FORMED_ENV_ACCESS_KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _WELL_FORMED_ENV_SECRET_ACCESS_KEY)
    warning_mock = _patch_warning(monkeypatch)

    provider = BedrockProvider(settings={})
    access_key, secret_key, _region = provider._resolve_credentials()

    assert (access_key, secret_key) == (_WELL_FORMED_ENV_ACCESS_KEY_ID, _WELL_FORMED_ENV_SECRET_ACCESS_KEY)
    assert warning_mock.call_count == 1
    logged_message = warning_mock.call_args[0][0]
    assert "SecretsService" in logged_message
    assert "environment" in logged_message


def test_resolve_credentials_no_vault_no_env_falls_through_to_iam_role(monkeypatch):
    """Neither source configured -> both creds are None (boto3 default/IAM role chain)."""
    _patch_vault(monkeypatch, _vault_returning(None))

    provider = BedrockProvider(settings={})
    access_key, secret_key, region = provider._resolve_credentials()

    assert access_key is None
    assert secret_key is None
    assert region == "us-east-1"


def test_vault_lookup_failure_is_logged_and_falls_back(monkeypatch):
    """A raising SecretsService lookup never propagates -- it logs and falls back."""
    vault = MagicMock()
    vault.get_secret.side_effect = RuntimeError("db locked")
    _patch_vault(monkeypatch, vault)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _WELL_FORMED_ENV_ACCESS_KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _WELL_FORMED_ENV_SECRET_ACCESS_KEY)
    warning_mock = _patch_warning(monkeypatch)

    provider = BedrockProvider(settings={})
    access_key, secret_key, _region = provider._resolve_credentials()

    assert (access_key, secret_key) == (_WELL_FORMED_ENV_ACCESS_KEY_ID, _WELL_FORMED_ENV_SECRET_ACCESS_KEY)
    # Two warnings: the vault-lookup failure, then the plain-text-fallback notice.
    assert warning_mock.call_count == 2
    assert "SecretsService lookup failed" in warning_mock.call_args_list[0][0][0]


def test_vault_secret_type_mismatch_is_rejected(monkeypatch):
    """A same-named secret of the wrong type is never trusted as Bedrock's credentials."""
    vault = _vault_returning(
        '{"aws_access_key_id": "AKIAWRONGTYPEWRONGT", "aws_secret_access_key": "x"}',
        secret_type="some_other_secret_type",
    )
    _patch_vault(monkeypatch, vault)
    warning_mock = _patch_warning(monkeypatch)

    provider = BedrockProvider(settings={})
    access_key, secret_key, _region = provider._resolve_credentials()

    assert access_key is None
    assert secret_key is None
    assert any("unexpected secret_type" in call.args[0] for call in warning_mock.call_args_list)


# The region reaches `boto3.client(region_name=...)` from a SecretsService entry,
# so it is validated before it can shape an endpoint host. Both directions are
# pinned by name: a pattern that rejects a real region turns a working
# deployment into a hard failure, which is worse than the injection the guard
# exists to stop -- so the accepted set is enumerated explicitly rather than
# trusted to a regex nobody re-reads.
@pytest.mark.parametrize(
    "region",
    [
        "us-east-1",
        "eu-west-1",
        "ap-southeast-4",
        "il-central-1",
        "me-central-1",
        "us-gov-west-1",
        "cn-northwest-1",
        "us-iso-east-1",
        "us-isob-east-1",
    ],
)
def test_every_real_aws_partition_is_accepted(region):
    assert _AWS_REGION_PATTERN.match(region), f"{region} is a real AWS region and must not be rejected"


@pytest.mark.parametrize(
    "value",
    [
        "us-east-1a",
        "evil.example.invalid",
        "us-east-1;curl http://x",
        "../../etc/passwd",
        "http://internal/",
        "US-EAST-1",
        "us-east",
        "",
    ],
)
def test_non_region_values_are_refused(value):
    assert not _AWS_REGION_PATTERN.match(value), f"{value!r} is not a region and must not reach boto3"


# --- is_available(): one resolution, threaded through (#15071) -----------------------
#
# is_available() used to call _resolve_credentials() once per keyword argument, taking
# the access key from one resolution and the secret key from the next. Both re-read
# mutable state -- provider settings, the process environment, and since #15023 the
# secrets vault -- so a change landing between the two produced a client built from a
# mismatched pair. boto3 does not reject that at construction; it fails opaquely at
# call time, and the blanket `except Exception` below turned it into a bare False.
#
# boto3 is an optional dependency and is not installed in CI, so every test here
# installs a stand-in module: `build_boto3_client` imports it inside the call, which
# resolves through sys.modules.


class _RotatingCredentials:
    """A ``_resolve_credentials`` stand-in returning a *different* pair on each call.

    Stands in for the source changing underneath the provider -- a settings reload,
    an environment mutation, a vault rotation. Each pair is stamped with its own
    generation marker, so a client built from two different resolutions is visible
    in the kwargs rather than merely possible in principle.
    """

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> tuple[str, str, str]:
        self.calls += 1
        marker = str(self.calls)
        return (aws_access_key_id(body=marker * 16), marker * 40, "us-east-1")


def _fake_boto3(monkeypatch) -> MagicMock:
    """Install a stand-in ``boto3`` module and return it."""
    module = MagicMock()
    monkeypatch.setitem(sys.modules, "boto3", module)
    return module


def _patch_debug(monkeypatch) -> MagicMock:
    """Collect ``logger.debug`` calls from the provider module."""
    debug_mock = MagicMock()
    monkeypatch.setitem(_PROVIDER_GLOBALS, "logger", MagicMock(debug=debug_mock, info=MagicMock(), warning=MagicMock()))
    return debug_mock


async def test_is_available_resolves_credentials_exactly_once(monkeypatch):
    """The single-resolution property, asserted directly so a reintroduced second call fails CI."""
    rotating = _RotatingCredentials()
    _fake_boto3(monkeypatch)
    provider = BedrockProvider(settings={})
    monkeypatch.setattr(provider, "_resolve_credentials", rotating)

    assert await provider.is_available() is True
    assert rotating.calls == 1


async def test_a_source_changing_mid_check_cannot_produce_a_mismatched_client(monkeypatch):
    """Every client built during one check carries an access key and secret from the SAME pair."""
    rotating = _RotatingCredentials()
    boto3_module = _fake_boto3(monkeypatch)
    provider = BedrockProvider(settings={})
    monkeypatch.setattr(provider, "_resolve_credentials", rotating)

    assert await provider.is_available() is True

    calls = boto3_module.client.call_args_list
    assert calls, "no boto3 client was built, so this test asserted nothing"
    for call in calls:
        access_key, secret_key = call.kwargs["aws_access_key_id"], call.kwargs["aws_secret_access_key"]
        generation = access_key[4]
        assert set(access_key[4:]) == {generation}, f"access key is not one generation: {access_key!r}"
        assert set(secret_key) == {generation}, "secret key came from a different resolution than the access key"


async def test_both_clients_of_one_check_are_built_from_the_same_credentials(monkeypatch):
    """The runtime client and the health-check client are the two clients in question."""
    rotating = _RotatingCredentials()
    boto3_module = _fake_boto3(monkeypatch)
    provider = BedrockProvider(settings={})
    monkeypatch.setattr(provider, "_resolve_credentials", rotating)

    await provider.is_available()

    built = [(c.kwargs["service_name"], c.kwargs["aws_access_key_id"]) for c in boto3_module.client.call_args_list]
    assert [service for service, _ in built] == ["bedrock-runtime", "bedrock"]
    assert len({access_key for _, access_key in built}) == 1, f"clients disagree on credentials: {built!r}"


async def test_is_available_omits_absent_credentials_so_the_iam_chain_applies(monkeypatch):
    """With nothing configured, boto3 must be left to its own chain rather than handed None."""
    _patch_vault(monkeypatch, _vault_returning(None))
    boto3_module = _fake_boto3(monkeypatch)

    assert await BedrockProvider(settings={}).is_available() is True

    calls = boto3_module.client.call_args_list
    assert calls, "no boto3 client was built, so this test asserted nothing"
    for call in calls:
        assert "aws_access_key_id" not in call.kwargs
        assert "aws_secret_access_key" not in call.kwargs
        assert call.kwargs["region_name"] == "us-east-1"


async def test_is_available_is_true_on_a_successful_list_foundation_models(monkeypatch):
    """Unchanged behaviour: a successful probe with configured credentials still returns True."""
    _patch_vault(
        monkeypatch,
        _vault_returning(
            '{"aws_access_key_id": "%s", "aws_secret_access_key": "%s", "region": "us-east-1"}'
            % (_WELL_FORMED_VAULT_ACCESS_KEY_ID, _WELL_FORMED_VAULT_SECRET_ACCESS_KEY)
        ),
    )
    boto3_module = _fake_boto3(monkeypatch)

    assert await BedrockProvider(settings={}).is_available() is True
    boto3_module.client.return_value.list_foundation_models.assert_called_with(maxResults=1)


async def test_is_available_is_false_when_the_probe_call_fails(monkeypatch):
    """Unchanged behaviour: any failure is still swallowed into False."""
    _patch_vault(monkeypatch, _vault_returning(None))
    boto3_module = _fake_boto3(monkeypatch)
    boto3_module.client.return_value.list_foundation_models.side_effect = RuntimeError("service unreachable")

    assert await BedrockProvider(settings={}).is_available() is False


async def test_a_failed_probe_never_logs_the_credential_or_a_fragment_of_one(monkeypatch):
    """AWS names the key it rejected; that message must not reach the log intact (#15080 precedent)."""
    _patch_vault(
        monkeypatch,
        _vault_returning(
            '{"aws_access_key_id": "%s", "aws_secret_access_key": "%s", "region": "us-east-1"}'
            % (_WELL_FORMED_VAULT_ACCESS_KEY_ID, _WELL_FORMED_VAULT_SECRET_ACCESS_KEY)
        ),
    )
    boto3_module = _fake_boto3(monkeypatch)
    boto3_module.client.return_value.list_foundation_models.side_effect = RuntimeError(
        f"UnrecognizedClientException: key {_WELL_FORMED_VAULT_ACCESS_KEY_ID} "
        f"with secret {_WELL_FORMED_VAULT_SECRET_ACCESS_KEY} was rejected"
    )
    debug = _patch_debug(monkeypatch)

    assert await BedrockProvider(settings={}).is_available() is False

    logged = " ".join(str(arg) for call in debug.call_args_list for arg in call.args)
    assert logged, "nothing was logged, so this test asserted nothing"
    assert _WELL_FORMED_VAULT_ACCESS_KEY_ID not in logged
    assert _WELL_FORMED_VAULT_SECRET_ACCESS_KEY not in logged
    # Not a fragment either: the 16 characters after the AKIA prefix are the secret part.
    assert _WELL_FORMED_VAULT_ACCESS_KEY_ID[4:] not in logged
    assert _WELL_FORMED_VAULT_SECRET_ACCESS_KEY[:16] not in logged
    # The diagnostic value of the line survives the scrubbing.
    assert "UnrecognizedClientException" in logged


# --- validate_credential_pair() (#15080) --------------------------------------------
#
# The AWS key pair reaches boto3 through the same vault-is-a-trust-boundary path as
# the region above, but travelled unvalidated after the formatting auto-fix d470c47c09
# dropped `_validate_credentials()` and #15062 restored only the vault lookup, not the
# validator. These tests exercise `validate_credential_pair()` directly (the well-formed
# and malformed shapes) and `_resolve_credentials()` end-to-end (a malformed vault entry
# is refused before it can reach `client_kwargs`).


@pytest.mark.parametrize(
    "access_key, secret_key",
    [
        (aws_access_key_id(body="A" * 16), "A" * 40),  # long-lived IAM user credentials
        (aws_access_key_id("ASIA", "0" * 16), "B" * 40),  # temporary STS credentials
        (None, None),  # IAM role authentication -- both absent is well-formed too
    ],
)
def test_well_formed_credential_pair_is_accepted(access_key, secret_key):
    """Counterweight: a validator that rejected everything would fail this too."""
    validate_credential_pair(access_key, secret_key)  # must not raise


@pytest.mark.parametrize(
    "access_key, secret_key",
    [
        (aws_access_key_id(body="A" * 16), None),  # secret key missing
        (None, "A" * 40),  # access key missing
        ("not-shaped-like-an-access-key", "A" * 40),  # wrong prefix/length
        (aws_access_key_id(body="a" * 16), "A" * 40),  # lowercase suffix, not the AWS charset
        (aws_access_key_id(body="A" * 15), "A" * 40),  # one character short
        (aws_access_key_id(body="A" * 16), "A" * 39),  # secret key one character short
        (aws_access_key_id(body="A" * 16), "A" * 41),  # secret key one character long
        (aws_access_key_id(body="A" * 16), "not base64 at all!!"),  # secret key outside the charset
        (aws_access_key_id(body="A" * 16), 12345),  # non-string secret key (malformed vault JSON)
        ([aws_access_key_id(body="A" * 16)], "A" * 40),  # non-string access key (malformed vault JSON)
    ],
)
def test_malformed_credential_pair_is_rejected(access_key, secret_key):
    with pytest.raises(ValueError):
        validate_credential_pair(access_key, secret_key)


def test_rejection_never_echoes_the_credential_value():
    """The whole point of #15080: a malformed value must never reach the exception text."""
    telltale = "TELLTALE-MARKER-VALUE-THAT-MUST-NEVER-APPEAR"
    with pytest.raises(ValueError) as excinfo:
        validate_credential_pair(aws_access_key_id(body=telltale[:16]), "A" * 40)
    assert telltale not in str(excinfo.value)
    assert "TELLTALE" not in str(excinfo.value)


def test_resolve_credentials_rejects_a_malformed_vault_pair(monkeypatch):
    """A malformed vault entry is refused inside `_resolve_credentials()` itself,
    before it can reach `client_kwargs` -- not left for boto3 to fail on later."""
    vault = _vault_returning(
        '{"aws_access_key_id": "not-an-aws-access-key", '
        '"aws_secret_access_key": "%s", "region": "eu-west-1"}' % _WELL_FORMED_VAULT_SECRET_ACCESS_KEY
    )
    _patch_vault(monkeypatch, vault)

    provider = BedrockProvider(settings={})
    with pytest.raises(ValueError) as excinfo:
        provider._resolve_credentials()
    assert "not-an-aws-access-key" not in str(excinfo.value)


# --- failed-access auditing (#15023 AC3, failure limb) --------------------------------
#
# get_secret() audits the two failures it can see itself -- no such entry, and an
# expired one. The three below are verdicts this module reaches *after* get_secret()
# has returned, so nothing but the caller can record them; before #15023 they were a
# logger.warning and a silent (None, None, None). The real row-writing is covered
# against a real database in services/secrets_audit_store_test.py; what is pinned here
# is that the provider reports each rejection, with the right reason, to the right
# principal -- and that it does NOT report the two get_secret() already owns.


def test_vault_lookup_exception_is_audited(monkeypatch):
    vault = MagicMock()
    vault.get_secret.side_effect = RuntimeError("db locked")
    _patch_vault(monkeypatch, vault)
    _patch_warning(monkeypatch)

    BedrockProvider(settings={})._resolve_credentials()

    vault.record_access_failure.assert_called_once_with(
        REASON_LOOKUP_ERROR,
        name=BEDROCK_VAULT_ENTRY_NAME,
        accessed_by=BEDROCK_ACCESSED_BY,
        secret_id=None,
    )


def test_secret_type_mismatch_is_audited_against_the_rejected_row(monkeypatch):
    vault = _vault_returning('{"aws_access_key_id": "x"}', secret_type="some_other_secret_type")
    _patch_vault(monkeypatch, vault)
    _patch_warning(monkeypatch)

    BedrockProvider(settings={})._resolve_credentials()

    vault.record_access_failure.assert_called_once_with(
        REASON_TYPE_MISMATCH,
        name=BEDROCK_VAULT_ENTRY_NAME,
        accessed_by=BEDROCK_ACCESSED_BY,
        secret_id="sec-1",
    )


def test_unparseable_vault_value_is_audited(monkeypatch):
    vault = _vault_returning("{not json at all")
    _patch_vault(monkeypatch, vault)
    _patch_warning(monkeypatch)

    BedrockProvider(settings={})._resolve_credentials()

    reason, kwargs = vault.record_access_failure.call_args[0][0], vault.record_access_failure.call_args[1]
    assert reason == REASON_MALFORMED_VALUE
    assert kwargs["secret_id"] == "sec-1"
    # The malformed value must not travel to the audit sink in any argument.
    assert "not json at all" not in str(vault.record_access_failure.call_args)


def test_absent_vault_entry_is_not_double_audited(monkeypatch):
    """get_secret() already wrote the not-found row; a second one here would double-count."""
    vault = _vault_returning(None)
    _patch_vault(monkeypatch, vault)

    BedrockProvider(settings={})._resolve_credentials()

    vault.record_access_failure.assert_not_called()


def test_a_failing_audit_sink_never_breaks_credential_resolution(monkeypatch):
    """Auditing is best-effort: a broken sink must not take the credential path down."""
    vault = MagicMock()
    vault.get_secret.side_effect = RuntimeError("db locked")
    vault.record_access_failure.side_effect = RuntimeError("audit sink down")
    _patch_vault(monkeypatch, vault)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _WELL_FORMED_ENV_ACCESS_KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _WELL_FORMED_ENV_SECRET_ACCESS_KEY)
    _patch_warning(monkeypatch)

    access_key, secret_key, _region = BedrockProvider(settings={})._resolve_credentials()

    assert (access_key, secret_key) == (_WELL_FORMED_ENV_ACCESS_KEY_ID, _WELL_FORMED_ENV_SECRET_ACCESS_KEY)
