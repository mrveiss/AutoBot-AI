# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""GET /vms/status answers from the SLM node registry (#24221)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import services
from services import fleet_registry

_FETCH = "services.fleet_registry._fetch_registry_nodes"


def _node(name, status):
    return {"hostname": name, "ip_address": "10.0.0.99", "status": status, "detected_roles": ["redis"]}


@pytest.mark.asyncio
async def test_each_node_is_reported_with_the_state_the_registry_holds():
    with patch(_FETCH, new=AsyncMock(return_value=[_node("a", "online"), _node("b", "offline")])):
        answer = await services.get_vms_status(admin_check=True)

    assert [(vm.name, vm.status) for vm in answer["vms"]] == [("a", "online"), ("b", "offline")]
    assert (answer["online_count"], answer["offline_count"], answer["overall_status"]) == (1, 1, "degraded")


@pytest.mark.asyncio
async def test_an_unreadable_registry_is_not_an_empty_fleet():
    with patch(_FETCH, new=AsyncMock(side_effect=RuntimeError("no control link"))):
        with pytest.raises(HTTPException) as refused:
            await services.get_vms_status(admin_check=True)

    assert refused.value.status_code == 503


@pytest.mark.asyncio
async def test_an_empty_registry_is_not_reported_healthy():
    with patch(_FETCH, new=AsyncMock(return_value=[])):
        answer = await services.get_vms_status(admin_check=True)

    assert (answer["total_count"], answer["overall_status"]) == (0, "unknown")


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{}, {"nodes": None}, {"nodes": [_node("a", "online"), "broken"], "total": 2}])
async def test_a_reply_that_is_no_node_list_is_not_a_fleet(payload):
    response = MagicMock(json=AsyncMock(return_value=payload))
    session = MagicMock()
    session.get.return_value.__aenter__ = AsyncMock(return_value=response)
    client = MagicMock(_get_session=AsyncMock(return_value=session))

    with (
        patch("services.slm_client.get_slm_client", return_value=client),
        patch.object(fleet_registry, "assert_egress_policy", AsyncMock()),
        pytest.raises(HTTPException) as refused,
    ):
        await services.get_vms_status(admin_check=True)

    assert refused.value.status_code == 503
