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
