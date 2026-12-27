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
from chat_workflow import browser_tool_handler, cot_events, stall_pending
from chat_workflow.approval_binding import TARGET_NOTE_KEY, approval_card, bind_decision
from chat_workflow.conversation import ConversationHandlerMixin
from chat_workflow.typed_values import mask_replies, mask_typed, scrub_result, shown_error, types_placeholder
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
        {"selector": "form.login > [aria-label='Enter your password']", "value": _TYPED},
        {"index": 4, "name": "Password", "value": _TYPED},
        {"fields": [{"name": "user", "value": "ann"}, {"name": "password", "value": _TYPED}]},
        {"fields": {"#password": _TYPED}},
        {"selector": "#pw", "content": _TYPED},
        {"selector": "#otp", "input": _TYPED},
        {"selector": "#password >> nth=0", "value": _TYPED},
        {"Selector": "#passcode", "Value": _TYPED},
    ],
)
def test_no_text_of_the_card_or_its_stored_message_holds_the_password(params):
    call = _call(params, description=f"Type {_TYPED} to sign in", verifier_flag=f"it types {_TYPED}")

    card = approval_card(_STATE, [call])
    stored = stall_pending._approval_message(card, "s1")

    assert _TYPED not in json.dumps([card, stored])
    assert REDACTED_PLACEHOLDER in card["metadata"]["command"]
    assert "hidden because the target looks like a password field" in card["content"]
    assert call["params"] == params, "the call itself is not changed"


@pytest.mark.parametrize(
    "selector",
    [
        "input#search",
        "#max_tokens",
        "#author",
        "#key",
        "#tokenizer_name",
        "#passport",
        "#spinner",
        "#note:not(.password)",
    ],
)
def test_an_ordinary_value_stays_readable(selector):
    card = approval_card(_STATE, [_call({"selector": selector, "value": "weather in Riga"})])

    assert card["metadata"]["calls"][0]["params"]["value"] == "weather in Riga"
    assert "weather in Riga" in card["metadata"]["command"]
    assert TARGET_NOTE_KEY not in card["metadata"]["calls"][0]


@pytest.mark.parametrize(
    "name, params",
    [
        ("fill_index", {"index": 4, "value": "ann"}),
        ("fill", {"selector": "input", "value": "ann"}),
        ("fill", {"selector": "#password, #search", "value": "ann"}),
        ("fill", {"selector": "#search", "data": "ann"}),
        ("fill", {"selector": "#search", "type": "password", "value": "ann"}),
        ("fill", {"selector": "input", "label": "password", "value": "ann"}),
        ("fill", {"selector": "#password-group input.form-control", "value": "ann"}),
        ("fill", {"selector": ".pin .note", "value": "ann"}),
        ("fillForm", {"selector": "input", "value": "ann"}),
        ("type_text", {"text": "ann"}),
    ],
)
def test_a_target_that_cannot_be_judged_is_said_on_the_card(name, params):
    card = approval_card(_STATE, [_call(params, name)])

    assert "ann" in card["metadata"]["command"]
    assert "does not show whether it is a password field" in card["content"]


@pytest.mark.parametrize("value", ["deploy", "ab"])
def test_a_call_beside_a_password_fill_is_shown_in_full(value):
    command = f"{value} --target {value}-host"
    shell = _call({"command": command}, "execute_command", command=command, description=f"Run {command}")
    fill = _call({"selector": "#password", "value": value})

    listed = approval_card(_STATE, [fill, shell])["metadata"]["calls"]
    leading = approval_card(_STATE, [shell, fill])

    assert listed[1]["params"] == {"command": command}
    assert leading["metadata"]["command"] == f"{command} (+1 more)"
    assert f"Run {command}" in leading["content"]
    assert listed[0]["params"]["value"] == REDACTED_PLACEHOLDER


def test_a_stored_reply_keeps_another_calls_parameters_exactly():
    shell = '<TOOL_CALL name="execute_command" params=\'{"command":"deploy --now"}\'>Run</TOOL_CALL>'
    fill = '<TOOL_CALL name="fill" params=\'{"selector":"#password","value":"deploy"}\'>Fill</TOOL_CALL>'

    masked = mask_replies([f"I will use deploy. {fill} {shell}"])[0]

    assert shell in masked
    assert "I will use deploy" not in masked


def test_a_call_that_would_type_the_placeholder_is_told_apart():
    assert types_placeholder("fill", {"selector": "#password", "value": REDACTED_PLACEHOLDER})
    assert not types_placeholder("fill", {"selector": "#password", "value": _TYPED})
    assert not types_placeholder("execute_command", {"command": REDACTED_PLACEHOLDER})


@pytest.mark.asyncio
async def test_the_browser_tool_refuses_the_placeholder():
    notice = await browser_tool_handler.validate_browser_params(
        "fill", {"selector": "#password", "value": REDACTED_PLACEHOLDER}
    )

    assert "was not typed" in notice


def test_the_call_event_and_the_hook_error_hold_no_password(monkeypatch):
    published: list = []
    monkeypatch.setattr(cot_events, "_try_publish", lambda *args: published.append(args))
    params = {"selector": "#password", "value": _TYPED}

    cot_events.emit_tool_call("fill", params)
    cot_events.emit_plan([_call(params, description=f"Type {_TYPED}")])
    error = shown_error(ValueError(f'fill("{_TYPED}") timed out'), [_TYPED])

    assert published and _TYPED not in json.dumps(published, default=str)
    assert _TYPED not in str(error) and type(error).__name__ == "ValueError"
    assert _TYPED not in json.dumps(scrub_result("fill", params, {"result": f"typed {_TYPED}"}))


def test_a_screenshot_is_not_rewritten_by_a_short_value():
    image = "iVBORw0KGgoAAAANSUhEUg"
    results: list[dict[str, Any]] = []

    browser_tool_handler.record_browser_success(
        "fill", {"selector": "#password", "value": "iVBO"}, {"success": True, "image": image}, results
    )

    assert results[0]["base64_image"] == image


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


@pytest.mark.parametrize(
    "description, shown",
    [
        ("Type aB7", f"Type {REDACTED_PLACEHOLDER}"),
        ("Type aB7, then aB7x", ""),
        ("Sign in to the portal", "Sign in to the portal"),
    ],
)
def test_a_short_value_is_not_in_the_typing_calls_own_description(description, shown):
    card = approval_card(_STATE, [_call({"selector": "#password", "value": "aB7"}, description=description)])

    assert card["content"].split("\n")[0] == shown if shown else "aB7" not in card["content"]


@pytest.mark.parametrize("value", ["deploy-key", "deploy&#45;key"])
def test_a_call_written_with_entities_is_judged_as_it_is_run(value):
    shell = '<TOOL_CALL name="execute_command" params=\'{"command":"a &amp; b"}\'>Run</TOOL_CALL>'
    params = f'{{"selector":"#pa&#115;sword","value":"{value}"}}'
    fill = f"<TOOL_CALL name=\"f&#105;ll\" params='{params}'>Fill</TOOL_CALL>"

    masked = mask_replies([f"Using deploy&#x2d;key and deploy-key. {fill} {shell}"])[0]

    assert "deploy" not in masked
    assert masked.endswith(shell)
    assert masked.count(REDACTED_PLACEHOLDER) == 3


def test_a_value_beside_an_unfinished_entity_is_masked_and_the_rest_stays():
    params = '{"selector":"#password","value":"&deploykey"}'
    fill = f"<TOOL_CALL name=\"fill\" params='{params}'>Fill</TOOL_CALL>"

    masked = mask_replies([f"see &ampdeploykeys, a &lt; b. {fill}"])[0]

    assert masked.startswith(f"see {REDACTED_PLACEHOLDER}s, a &lt; b. <TOOL_CALL")
    assert "deploykey" not in masked


@pytest.mark.parametrize("description", ["Fill", "Fill the [tool call form]"])
def test_a_quoted_attribute_selector_is_judged_and_the_text_around_it_stays(description):
    params = """{"selector":"input[type='password']","value":"deploykey"}"""
    fill = f"<TOOL_CALL name=\"fill\" params='{params}'>{description}</TOOL_CALL>"

    masked = mask_replies([f"I typed deploykey. {fill} See d['a']."])[0]

    assert "deploykey" not in masked and masked.count(REDACTED_PLACEHOLDER) == 2
    assert masked.startswith(f"I typed {REDACTED_PLACEHOLDER}. <TOOL_CALL") and masked.endswith(" See d['a'].")


@pytest.mark.parametrize(
    "flag, said",
    [
        ("The destination is unstable.", "its explanation is hidden"),
        ("It types ab into the form.", f"It types {REDACTED_PLACEHOLDER} into"),
    ],
)
def test_every_verifier_flag_gives_a_visible_line(flag, said):
    params = {"selector": "#password", "value": "ab"}
    call = _call(params, verifier_flag=flag)

    card = approval_card(_STATE, [call])
    decision = bind_decision({"approved": True}, [call])

    assert "The adversarial verifier flagged fill." in card["content"]
    assert said in card["content"]
    assert decision["flag_seen"] == [shown_call_fingerprint("fill", params)]


def test_a_reply_with_another_call_is_stored_as_written():
    other = '<TOOL_CALL name="respond" params=\'{"text":"write <TOOL_ CALL like this"}\'>Say</TOOL_CALL>'
    fill = '[TOOL_CALL name="fill" params=\'{"selector":"#password","value":"hunter22"}\']Fill[/TOOL_CALL]'

    masked = mask_replies([f"Using hunter22 [and <TOOL_ CALL]. {fill} {other} hunter22"])[0]

    assert "hunter22" not in masked
    assert masked.startswith(f'Using {REDACTED_PLACEHOLDER} [and <TOOL_ CALL]. <TOOL_CALL name="fill"')
    assert masked.endswith(f"{other} {REDACTED_PLACEHOLDER}")


def test_a_call_with_a_mixed_bracket_tag_keeps_the_call_after_it():
    fill = '<TOOL_CALL name="fill" params=\'{"selector":"#password","value":"hunter22"}\']Fill</TOOL_CALL>'
    other = '<TOOL_CALL name="respond" params=\'{"text":"ok"}\'>Say</TOOL_CALL>'

    masked = mask_replies([f"{fill} then {other}"])[0]

    assert "hunter22" not in masked
    assert '"selector": "#password"' in masked
    assert masked.endswith(f" then {other}")


def test_a_typing_call_neither_reading_can_parse_stores_no_params():
    masked = mask_replies(['<TOOL_CALL name="fill" params=\'{"value":hunter22\'>Fill hunter22</TOOL_CALL>'])[0]

    assert "hunter22" not in masked
