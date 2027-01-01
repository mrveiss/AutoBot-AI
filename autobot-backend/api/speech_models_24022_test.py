# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Administrators download, stop and remove a speech model, on the SLM's page only (#24022, #24187)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import speech_models as routes
from auth_service_opt_in import SERVICE_OPT_IN_ATTR
from autobot_shared.auth import slm_action
from media.audio import model_download_job as job


@pytest.fixture
def work(monkeypatch):
    calls = MagicMock()
    calls.start_download, calls.request_stop, calls.remove_model = AsyncMock(), AsyncMock(), AsyncMock()
    for name in ("start_download", "request_stop", "remove_model"):
        monkeypatch.setattr(job, name, getattr(calls, name))
    model = MagicMock(model_id="org/model")
    monkeypatch.setattr(routes.speech_models, "find_speech_model", lambda mid: model if mid == "org/model" else None)
    monkeypatch.setattr(routes, "_out", AsyncMock(return_value="shown"))
    monkeypatch.setattr(routes, "audit_log_from_request", AsyncMock())
    monkeypatch.setattr(routes, "emit_compliance", MagicMock())
    calls.model = model
    return calls


def test_each_change_names_its_own_action_and_admits_no_service_by_name():
    changing = {route.path.rsplit("/", 1)[-1]: route for route in routes.router.routes if "POST" in route.methods}
    gates = {
        name: [getattr(d.call, "slm_action", None) for d in route.dependant.dependencies]
        for name, route in changing.items()
    }

    assert {name: [action for action in found if action] for name, found in gates.items()} == {
        "download": [slm_action.SPEECH_MODEL_DOWNLOAD],
        "stop": [slm_action.SPEECH_MODEL_STOP],
        "remove": [slm_action.SPEECH_MODEL_REMOVE],
    }
    assert not [route for route in changing.values() if getattr(route.endpoint, SERVICE_OPT_IN_ATTR, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("refusal", "result"), [(None, "success"), (job.Refused("in_use"), "denied")])
async def test_a_removal_is_audited_whatever_came_of_it(work, refusal, result):
    work.remove_model.side_effect = refusal
    body = routes.SpeechModelRequest(model_id="org/model")

    if refusal is None:
        await routes.remove_speech_model(body, MagicMock(), {"user_id": "slm:ada"})
    else:
        with pytest.raises(HTTPException) as refused:
            await routes.remove_speech_model(body, MagicMock(), {"user_id": "slm:ada"})
        assert (refused.value.status_code, refused.value.detail) == (409, "in_use")

    work.remove_model.assert_awaited_once_with(work.model)
    audit = routes.audit_log_from_request.await_args.kwargs
    assert (audit["operation"], audit["result"], audit["resource"]) == ("speech_model.remove", result, "org/model")
    routes.emit_compliance.assert_called_once()


@pytest.mark.asyncio
async def test_a_name_the_registry_does_not_offer_removes_nothing(work):
    body = routes.SpeechModelRequest(model_id="../../etc")

    with pytest.raises(HTTPException) as refused:
        await routes.remove_speech_model(body, MagicMock(), {"user_id": "slm:ada"})

    assert refused.value.status_code == 404
    work.remove_model.assert_not_awaited()
