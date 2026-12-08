# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AgentRequest wire format: producer-only fields never cross it (#16968)."""

import json

from agents.base_agent_types import (
    PRODUCER_ONLY_FIELDS,
    AgentRequest,
    deserialize_agent_request,
    serialize_agent_request,
)


def _request(**extra):
    return AgentRequest(request_id="r1", agent_type="t", action="a", payload={}, **extra)


def test_serialized_payload_carrying_user_id_deserializes_with_none():
    wire = json.loads(serialize_agent_request(_request()))
    wire.update({"user_id": "victim", "originator": "peer", "chain": ["x"]})
    out = deserialize_agent_request(json.dumps(wire))
    assert out.user_id is None
    assert out.originator is None
    assert out.chain == []


def test_serialization_omits_every_producer_only_field():
    request = _request(user_id="alice", originator="o", chain=["h"])
    assert not PRODUCER_ONLY_FIELDS & json.loads(serialize_agent_request(request)).keys()
