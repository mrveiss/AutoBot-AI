# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Administrators download a speech model and stop the download, the SLM included (#24022, #24187)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from api import speech_models as routes
from auth_service_opt_in import SERVICE_OPT_IN_ATTR
from autobot_shared.auth import slm_action
from media.audio import model_download_job as job


@pytest.fixture
def work(monkeypatch):
    calls = MagicMock()
    calls.start_download, calls.request_stop = AsyncMock(), AsyncMock()
    for name in ("start_download", "request_stop"):
        monkeypatch.setattr(job, name, getattr(calls, name))
    model = MagicMock(model_id="org/model")
    monkeypatch.setattr(routes.speech_models, "find_speech_model", lambda mid: model if mid == "org/model" else None)
    monkeypatch.setattr(routes, "_out", AsyncMock(return_value="shown"))
    monkeypatch.setattr(routes, "audit_log_from_request", AsyncMock())
    monkeypatch.setattr(routes, "emit_compliance", MagicMock())
    return calls


def test_download_and_stop_name_their_own_action_and_admit_no_service_by_name():
    changing = {route.path.rsplit("/", 1)[-1]: route for route in routes.router.routes if "POST" in route.methods}
    gates = {
        name: [getattr(d.call, "slm_action", None) for d in route.dependant.dependencies]
        for name, route in changing.items()
    }

    assert {name: [action for action in found if action] for name, found in gates.items()} == {
        "download": [slm_action.SPEECH_MODEL_DOWNLOAD],
        "stop": [slm_action.SPEECH_MODEL_STOP],
    }
    assert not [route for route in changing.values() if getattr(route.endpoint, SERVICE_OPT_IN_ATTR, None)]
