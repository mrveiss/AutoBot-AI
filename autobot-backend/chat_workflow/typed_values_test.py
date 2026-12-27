# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A value typed into a password field is in no shown or stored copy of the call (#24000)."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from chat_workflow import browser_tool_handler, stall_pending
from chat_workflow.approval_binding import TARGET_NOTE_KEY, approval_card, bind_decision
from chat_workflow.conversation import ConversationHandlerMixin
from chat_workflow.typed_values import mask_replies, mask_typed
from services.ai_line_enforcement import shown_call_fingerprint

_TYPED = "correct-horse-staple"
_STATE = {"session_id": "s1", "terminal_session_id": "t1"}


def _call(params: dict[str, Any], name: str = "fill", **extra: Any) -> dict[str, Any]:
    return {"name": name, "params": params, "needs_approval": True, **extra}


@pytest.mark.parametrize(
    "params",
    [
        {"selector": "input[type=password]", "value": _TYPED},
        {"selector": "#loginPassword", "value": _TYPED},
        {"selector": "input#user-pwd", "value": _TYPED},
        {"selector": "#f1", "label": "Enter your password", "value": _TYPED},
        {"fields": [{"name": "user", "value": "ann"}, {"name": "password", "value": _TYPED}]},
        {"fields": {"#password": _TYPED}},
    ],
)
def test_no_text_of_the_card_or_its_stored_message_holds_the_password(params):
    call = _call(params, description=f"Type {_TYPED} to sign in", verifier_flag=f"it types {_TYPED}")

    card = approval_card(_STATE, [call])
    stored = stall_pending._approval_message(card, "s1")

    assert _TYPED not in json.dumps([card, stored])
    assert REDACTED_PLACEHOLDER in card["metadata"]["command"]
    assert call["params"] == params, "the call itself is not changed"


def test_an_ordinary_value_stays_readable():
    card = approval_card(_STATE, [_call({"selector": "input#search", "value": "weather in Riga"})])

    assert card["metadata"]["calls"][0]["params"]["value"] == "weather in Riga"
    assert "weather in Riga" in card["metadata"]["command"]
    assert TARGET_NOTE_KEY not in card["metadata"]["calls"][0]


@pytest.mark.parametrize(
    "name, params",
    [
        ("fill_index", {"index": 4, "value": "ann"}),
        ("fill", {"selector": "input", "value": "ann"}),
        ("type_text", {"text": "ann"}),
    ],
)
def test_a_target_that_cannot_be_judged_is_said_on_the_card(name, params):
    card = approval_card(_STATE, [_call(params, name)])

    assert "ann" in card["metadata"]["command"]
    assert "does not show whether it is a password field" in card["content"]


def test_masking_leaves_the_approval_fingerprint_on_the_raw_call():
    params = {"selector": "#password", "value": _TYPED}

    decision = bind_decision({"approved": True}, [_call(params)])

    assert decision["bound"] == [shown_call_fingerprint("fill", {"selector": "#password", "value": _TYPED})]
    assert mask_typed("fill", params).params["value"] == REDACTED_PLACEHOLDER
    assert params["value"] == _TYPED


def test_a_stored_reply_masks_the_call_and_the_prose():
    reply = (
        f"I will sign in with {_TYPED}. "
        f'<TOOL_CALL name="fill" params=\'{{"selector":"#password","value":"{_TYPED}"}}\'>Fill</TOOL_CALL>'
    )

    masked = mask_replies([reply, f"Done, {_TYPED} was accepted."])

    assert _TYPED not in json.dumps(masked)
    assert '"selector": "#password"' in masked[0]


def test_a_reply_with_no_password_is_left_byte_for_byte():
    reply = '<TOOL_CALL name="fill" params=\'{"selector":"#search","value":"query"}\'>Search</TOOL_CALL>'

    assert mask_replies([reply]) == [reply]


@pytest.mark.asyncio
async def test_the_conversation_history_holds_no_password(monkeypatch):
    seen: list[str] = []
    handler = ConversationHandlerMixin()
    monkeypatch.setattr(handler, "_update_conversation_history", lambda _s, _m, reply, _i: seen.append(reply))

    async def saved(*_args):
        return None

    monkeypatch.setattr(handler, "_save_conversation_history", saved)
    monkeypatch.setattr("chat_workflow.conversation.schedule_refresh", lambda *_a: None)
    reply = f'<TOOL_CALL name="fill" params=\'{{"selector":"#password","value":"{_TYPED}"}}\'>x</TOOL_CALL>'

    await handler._persist_conversation("s1", MagicMock(), "sign me in", reply)

    assert seen and _TYPED not in seen[0]


def test_the_stored_step_messages_of_an_approved_call_hold_no_password():
    params = {"selector": "#password", "value": _TYPED}
    results: list[dict[str, Any]] = []

    message = browser_tool_handler.record_browser_success(
        "fill", params, {"success": True, "message": f"filled {_TYPED}"}, results
    )

    assert _TYPED not in json.dumps([message.content, message.metadata, results])
