# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24336: what a connector's settings hold is masked literally, also where no pattern knows it for a secret."""

from __future__ import annotations

from datetime import datetime

import pytest

from knowledge.connectors.external_adapter import ExternalConnectorAdapter
from knowledge.connectors.models import ConnectorConfig, SyncResult
from knowledge.connectors.secret_values import known_value_mask

_PIN = "Zr4k" * 2
_TOKEN = "Qm7-" * 4
_ADDRESS = "https:" + "//%s@host.example.invalid/hook" % _TOKEN


def _adapter() -> ExternalConnectorAdapter:
    config = {"entrypoint": "main.py", "source_config": {"pwd": _PIN, "address": _ADDRESS, "mode": "incremental"}}
    return ExternalConnectorAdapter(
        ConnectorConfig(connector_id="c1", connector_type="external_adapter", name="n", config=config)
    )


@pytest.mark.parametrize("secret", [_PIN, _TOKEN, _ADDRESS], ids=["password", "token-of-the-address", "address"])
def test_a_stored_value_does_not_reach_the_result_of_a_run(secret) -> None:
    result = SyncResult(connector_id="c1", started_at=datetime(2026, 1, 1), completed_at=None, status="failed")

    _adapter()._handle_trace({"trace": {"error": {"message": "refused for %s, sorry" % secret}}}, result)

    assert len(result.errors) == 1 and secret not in result.errors[0]
    assert "sorry" in result.errors[0]


def test_words_numbers_and_short_values_stay_readable() -> None:
    mask = known_value_mask({"source_config": {"mode": "incremental", "since": "2026-01-01", "pwd": "ab1"}})

    assert mask("incremental run since 2026-01-01, ab1") == "incremental run since 2026-01-01, ab1"


def test_settings_that_name_no_secret_stay_readable() -> None:
    plain = {
        "keywords": "alpha-release",
        "author": "jane-doe-9",
        "project_key": "PROJ-2026",
        "seed_urls": ["docs"],
        "max_tokens": 4096,
        "since": "2026-01-01T10:30:00Z",
        "credentials": {"type": "service_account", "token_uri": "token-endpoint-1"},
    }
    text = "alpha-release jane-doe-9 PROJ-2026 docs 4096 2026-01-01T10:30:00Z service_account token-endpoint-1"

    assert known_value_mask({"source_config": plain})(text) == text


@pytest.mark.parametrize("name", ["apiKey", "x-api-key", "client_secret", "access_tokens", "Authorization", "pwd"])
def test_a_short_value_under_a_secret_name_is_masked(name) -> None:
    assert _PIN[:5] not in known_value_mask({"source_config": {name: _PIN[:5]}})("was %s" % _PIN[:5])


def test_a_stream_is_known_by_its_own_name() -> None:
    adapter = _adapter()

    (source,) = adapter._catalog_to_sources({"streams": [{"name": "hook-%s" % _TOKEN}]})

    assert (source.source_id, source.path) == ("stream:hook-%s" % _TOKEN, "hook-%s" % _TOKEN)
    assert _TOKEN not in source.name
