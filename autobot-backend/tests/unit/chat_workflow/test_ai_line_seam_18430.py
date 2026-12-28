# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat tool seam resolves each tool ACTION's AI line (#18430).

Same call, different line, different outcome: line 1 passes through, line 2 is held with a pending
approval, line 3 is refused. The contrasts are in the same test so a seam that ignored the line would
fail on one side of each.
"""

from types import SimpleNamespace

import pytest

from autobot_shared.ai_lines import AiLine
from chat_workflow.tool_dispatch_guards import NOT_RUN_NEEDS_APPROVAL
from tests.unit.chat_workflow.test_ai_line_support import VERIFIED_COMPANY, arun_guard, hold_kind

L1, L2, L3 = AiLine.AUTONOMOUS, AiLine.DRAFT_THEN_SEND, AiLine.NEVER
RELAXED = ["pushing commits", "sending externally"]


def _ctx(**kw) -> SimpleNamespace:
    base = {
        "requires_approval_before": [],
        "work_item_id": None,
        "context": {"verified_company_id": VERIFIED_COMPANY},
        "session_id": "s",
    }
    return SimpleNamespace(**{**base, **kw})


@pytest.mark.asyncio
async def test_each_action_of_one_tool_gets_its_own_line():
    lines = {"crm:read": L1, "crm:send": L2, "crm:delete": L3}
    outcomes = {}
    for action in ("read", "send", "delete"):
        results: list = []
        message, filed = await arun_guard({"name": "crm", "params": {"action": action}}, _ctx(), results, stored=lines)
        outcomes[action] = (hold_kind(message), filed, results and results[0]["status"])
    assert outcomes == {
        "read": (None, 0, []),
        "send": ("held", 0, "error"),  # held: no queue row, a stated not-run result (#23111)
        "delete": ("refused", 0, "error"),
    }


@pytest.mark.asyncio
async def test_a_refusal_carries_the_line_and_is_not_an_approval_request():
    results: list = []
    message, filed = await arun_guard(
        {"name": "crm", "params": {"action": "delete"}}, _ctx(), results, stored={"crm:delete": L3}
    )
    assert message.metadata["error"] is True and message.metadata["approval_required"] is False
    assert message.metadata["line"] == "never" and filed == 0 and "never touches" in message.content


@pytest.mark.asyncio
async def test_a_held_call_with_no_card_is_a_stated_not_run_result_and_files_no_queue_row():
    message, _ = await arun_guard({"name": "crm", "params": {"action": "send"}}, _ctx(), [], stored={"crm:send": L2})
    assert "approval_id" not in message.metadata and message.metadata["needs_approval"] is True
    assert message.metadata["line"] == "draft_then_send" and NOT_RUN_NEEDS_APPROVAL in message.content


@pytest.mark.asyncio
async def test_a_persons_yes_covers_only_the_calls_they_were_shown_and_never_line_three():
    from services.ai_line_enforcement import shown_call_fingerprint

    lines = {"crm:send": L2, "crm:delete": L3}
    send = {"name": "crm", "params": {"action": "send", "to": "a"}}
    other = {"name": "crm", "params": {"action": "send", "to": "b"}}
    delete = {"name": "crm", "params": {"action": "delete"}}
    shown = frozenset({shown_call_fingerprint("crm", send["params"]), shown_call_fingerprint("crm", delete["params"])})
    held, _ = await arun_guard(send, _ctx(), [], stored=lines)
    passed, _ = await arun_guard(send, _ctx(approved_fingerprints=shown), [], stored=lines)
    not_shown, _ = await arun_guard(other, _ctx(approved_fingerprints=shown), [], stored=lines)
    refused, _ = await arun_guard(delete, _ctx(approved_fingerprints=shown), [], stored=lines)
    assert (hold_kind(held), passed, hold_kind(not_shown), hold_kind(refused)) == ("held", None, "held", "refused")


@pytest.mark.asyncio
async def test_a_request_cannot_satisfy_line_two_through_its_own_context():
    ctx = _ctx(
        context={"verified_company_id": VERIFIED_COMPANY, "approved_fingerprints": ["x"], "person_approved": True}
    )
    message, _ = await arun_guard({"name": "crm", "params": {"action": "send"}}, ctx, [], stored={"crm:send": L2})
    assert message is not None and hold_kind(message) == "held"


@pytest.mark.asyncio
async def test_the_requests_own_company_claim_never_scopes_a_decision():
    """A caller naming another company (or none) must not skip the stored `never` of the authenticated one."""
    ctx = _ctx(context={"company_id": "00000000-0000-0000-0000-000000000099"})
    message, _ = await arun_guard(
        {"name": "crm", "params": {"action": "delete"}}, ctx, [], verified_company=False, stored={"crm:delete": L3}
    )
    assert (
        hold_kind(message) == "refused" and message.metadata["line"] == "never"
    )  # no verified company: refused outright


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, "", "not-a-uuid", "12345"])
async def test_a_missing_or_malformed_verified_company_refuses_a_mutating_action(bad):
    ctx = _ctx(context={"verified_company_id": bad})
    message, filed = await arun_guard({"name": "write_file", "params": {}}, ctx, [], verified_company=False, stored=L1)
    assert hold_kind(message) == "refused" and filed == 0
    # Contrast: a tool the catalogue knows is a read still runs without a company.
    read, _ = await arun_guard({"name": "read_file", "params": {}}, ctx, [], verified_company=False)
    assert read is None


@pytest.mark.asyncio
async def test_an_unknown_tool_is_held_when_unset_and_a_known_read_runs():
    held, filed = await arun_guard({"name": "some_mcp_tool", "params": {}}, _ctx(), [])
    free, _ = await arun_guard({"name": "get_text", "params": {}}, _ctx(), [])
    reply, _ = await arun_guard({"name": "respond", "params": {}}, _ctx(), [])
    assert hold_kind(held) == "held" and filed == 0
    assert free is None and reply is None


@pytest.mark.asyncio
async def test_a_work_item_category_still_holds_a_tool_the_company_set_to_line_one():
    ctx = _ctx(requires_approval_before=["pushing commits"], work_item_id="wi-1")
    held, _ = await arun_guard({"name": "git_push"}, ctx, [], stored=L1, slm_relaxed=RELAXED)
    free, _ = await arun_guard({"name": "git_push"}, _ctx(), [], stored=L1, slm_relaxed=RELAXED)
    assert held is not None and held.metadata["category"] == "pushing commits"
    assert free is None  # contrast: no declaration, category relaxed, line 1 set -> it runs


@pytest.mark.asyncio
async def test_an_unreadable_store_refuses_rather_than_runs():
    message, filed = await arun_guard({"name": "crm", "params": {"action": "read"}}, _ctx(), [], store_unavailable=True)
    assert hold_kind(message) == "refused" and filed == 0


USER = "00000000-0000-0000-0000-000000000042"


def _me(**kw) -> SimpleNamespace:
    """A signed-in user with NO company: only the verified user id."""
    return _ctx(context={"verified_user_id": USER}, **kw)


@pytest.mark.asyncio
async def test_a_user_with_no_company_gets_line_two_and_can_approve_their_own_shown_call():
    from services.ai_line_enforcement import shown_call_fingerprint

    call = {"name": "write_file", "params": {"path": "a.md"}}
    held, filed = await arun_guard(call, _me(), [], verified_company=False, slm_relaxed=["writing files"])
    shown = frozenset({shown_call_fingerprint("write_file", call["params"])})
    passed, _ = await arun_guard(
        call, _me(approved_fingerprints=shown), [], verified_company=False, slm_relaxed=["writing files"]
    )
    assert hold_kind(held) == "held" and filed == 0 and passed is None


@pytest.mark.asyncio
async def test_a_user_with_no_company_runs_a_read_and_a_forged_company_is_still_refused():
    read, _ = await arun_guard({"name": "read_file", "params": {}}, _me(), [], verified_company=False)
    assert read is None
    forged = _ctx(context={"verified_company_id": "not-a-uuid", "verified_user_id": USER})
    refused, filed = await arun_guard(
        {"name": "write_file", "params": {}}, forged, [], verified_company=False, stored=L1
    )
    assert hold_kind(refused) == "refused" and filed == 0


# -- an unregistered name is not an action (it reaches the unknown_tool error), a registered MCP tool is ---------


def _mcp(found, raises=False):
    from unittest.mock import AsyncMock, MagicMock, patch

    dispatcher = MagicMock(_cache_loaded=True)
    dispatcher.has_tool = AsyncMock(
        side_effect=RuntimeError("registry down") if raises else None, return_value=found is not None
    )
    dispatcher.ensure_loaded = AsyncMock()
    dispatcher.find_tool = (
        MagicMock(side_effect=RuntimeError("registry down")) if raises else MagicMock(return_value=found)
    )
    dispatcher.refresh_tool_cache = AsyncMock()
    return patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher)


async def _line_guard(name, mcp):
    from chat_workflow.tool_handler import ToolHandlerMixin

    handler = ToolHandlerMixin.__new__(ToolHandlerMixin)
    with mcp:
        message, _ = await arun_guard_via(handler, {"name": name, "params": {}})
    return message


async def arun_guard_via(handler, call):
    from tests.unit.chat_workflow.test_ai_line_support import ai_line_world

    ctx = _ctx(consecutive_invalid_tool_calls=0)
    with ai_line_world():
        return await handler._enforce_ai_line(call, ctx, []), 0


@pytest.mark.asyncio
async def test_a_name_registered_nowhere_has_no_line_and_reaches_the_unknown_tool_path():
    message = await _line_guard("no_such_tool", _mcp(None))
    assert message.metadata["message_type"] == "unknown_tool"  # explicit verdict, not "None" (which would mean line 1)


@pytest.mark.asyncio
async def test_a_tool_registered_with_mcp_but_absent_from_the_catalogue_is_still_held_when_unset():
    held = await _line_guard("some_registered_mcp_tool", _mcp({"name": "some_registered_mcp_tool"}))
    assert held is not None and hold_kind(held) == "held"


@pytest.mark.asyncio
async def test_an_unreadable_registry_keeps_the_line_rather_than_dropping_it():
    held = await _line_guard("some_registered_mcp_tool", _mcp(None, raises=True))
    assert held is not None and hold_kind(held) == "held"


@pytest.mark.asyncio
async def test_a_name_judged_unregistered_never_reaches_mcp_dispatch_even_if_the_registry_then_has_it():
    """The race: the seam sees no tool, a TTL refresh then registers it. The seam's verdict is explicit, so
    ``_try_mcp_dispatch`` is never called and the agent gets the unknown_tool error."""
    from unittest.mock import AsyncMock, patch

    from chat_workflow.tool_handler import ToolHandlerMixin

    handler = ToolHandlerMixin.__new__(ToolHandlerMixin)
    results: list = []
    late = AsyncMock(return_value="would have run")
    with (
        patch("chat_workflow.tool_handler.is_registered_tool", AsyncMock(return_value=False)),
        patch("chat_workflow.tool_handler._try_mcp_dispatch", late),
        ai_line_world_cm(),
    ):
        messages = [
            m
            async for m in handler._dispatch_tool_call(
                {"name": "late_tool", "params": {}},
                "s",
                "t",
                "http://x",
                "m",
                results,
                [],
                ctx=_ctx(consecutive_invalid_tool_calls=0, agent_context=None),
            )
            if not isinstance(m, tuple)
        ]
    late.assert_not_awaited()
    assert messages[0].metadata["message_type"] == "unknown_tool" and results[0]["status"] == "error"


def ai_line_world_cm():
    from tests.unit.chat_workflow.test_ai_line_support import ai_line_world

    return ai_line_world()


@pytest.mark.asyncio
async def test_a_tool_found_by_mcp_dispatch_is_resolved_against_its_line_again():
    """Belt and braces: even if the seam was skipped, `_try_mcp_dispatch` holds an unset mutating MCP tool."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from chat_workflow.tool_handler import _try_mcp_dispatch

    dispatcher = MagicMock()
    dispatcher.ensure_loaded = AsyncMock()
    dispatcher.find_tool = MagicMock(return_value={"name": "some_mcp_tool", "input_schema": {}})
    dispatcher.dispatch = AsyncMock()
    results: list = []
    with patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher), ai_line_world_cm():
        held = await _try_mcp_dispatch("some_mcp_tool", {"name": "some_mcp_tool", "params": {}}, results, ctx=_ctx())
    assert held is not None and hold_kind(held) == "held"
    dispatcher.dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_approved_non_command_call_runs_once_and_its_repeat_is_held_22283():
    """One yes, one run for every tool kind: the same approved call twice in a resumed turn (#22283)."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from services.ai_line_enforcement import shown_call_fingerprint

    lines = {"crm:send": L2}
    send = {"name": "crm", "params": {"action": "send", "to": "a"}}
    ctx = _ctx(approved_fingerprints=frozenset({shown_call_fingerprint("crm", send["params"])}))
    dispatcher = MagicMock(has_tool=AsyncMock(return_value=False))
    with patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher):
        first, _ = await arun_guard(dict(send), ctx, [], stored=lines)
        second, _ = await arun_guard(dict(send), ctx, [], stored=lines)
    assert first is None
    assert second is not None and hold_kind(second) == "held"
    assert ctx.approved_fingerprints == frozenset()


async def _dispatch_mcp_call(handler, call, ctx, dispatcher, lines):
    """One MCP-registry call down the real ``_dispatch_tool_call`` path: the seam guard, then ``_try_mcp_dispatch``."""
    from unittest.mock import AsyncMock, patch

    from tests.unit.chat_workflow.test_ai_line_support import ai_line_world

    hooks = "chat_workflow.tool_handler"
    with (
        patch("chat_workflow.tool_handler.is_registered_tool", AsyncMock(return_value=True)),
        patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher),
        patch(f"{hooks}._run_before_tool_execute_hook", AsyncMock(return_value=None)),
        patch(f"{hooks}._emit_after_tool_execute", AsyncMock(side_effect=lambda _n, text, *_a, **_k: text)),
        patch(f"{hooks}.caller_identity", return_value={}),
        ai_line_world(stored=lines),
    ):
        return [m async for m in handler._dispatch_tool_call(call, "s", "t", "http://x", "m", [], [], ctx=ctx)]


def _mcp_world():
    from unittest.mock import AsyncMock, MagicMock

    from chat_workflow.tool_handler import ToolHandlerMixin

    dispatcher = MagicMock()
    dispatcher.ensure_loaded = AsyncMock()
    dispatcher.find_tool = MagicMock(return_value={"name": "crm", "input_schema": {}})
    dispatcher.has_tool = AsyncMock(return_value=True)
    dispatcher.dispatch = AsyncMock(return_value={"bridge": "b", "success": True, "result": "sent"})
    return ToolHandlerMixin.__new__(ToolHandlerMixin), dispatcher


def _mcp_call():
    return {"name": "crm", "arguments": {"action": "send", "to": "a"}}


def _approved_mcp_ctx():
    from services.ai_line_enforcement import shown_call_fingerprint

    fingerprint = shown_call_fingerprint("crm", _mcp_call()["arguments"])
    return _ctx(approved_fingerprints=frozenset({fingerprint}), consecutive_invalid_tool_calls=0, agent_context=None)


@pytest.mark.asyncio
async def test_an_approved_mcp_registry_tool_runs_once_though_enforced_twice_22283():
    """The seam guard and `_try_mcp_dispatch` both enforce the line; one yes must still reach the dispatcher."""
    handler, dispatcher = _mcp_world()
    ctx = _approved_mcp_ctx()
    messages = await _dispatch_mcp_call(handler, _mcp_call(), ctx, dispatcher, {"crm:send": L2})
    dispatcher.dispatch.assert_awaited_once()
    assert [m.type for m in messages] == ["tool_result"]
    assert ctx.approved_fingerprints == frozenset()  # consumed by the run
    assert ctx.consumed_grant is None  # and the grant was spent by the second pass


@pytest.mark.asyncio
async def test_the_same_approved_mcp_call_issued_twice_runs_then_is_held_22283():
    handler, dispatcher = _mcp_world()
    ctx = _approved_mcp_ctx()
    lines = {"crm:send": L2}
    first = await _dispatch_mcp_call(handler, _mcp_call(), ctx, dispatcher, lines)
    second = await _dispatch_mcp_call(handler, _mcp_call(), ctx, dispatcher, lines)
    assert [m.type for m in first] == ["tool_result"]
    assert [hold_kind(m) for m in second] == ["held"]
    dispatcher.dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_grant_never_lets_a_different_call_with_the_same_fingerprint_run_22283():
    """The grant belongs to the call it was earned by, not to its fingerprint."""
    from unittest.mock import patch

    _, dispatcher = _mcp_world()
    ctx = _approved_mcp_ctx()
    lines = {"crm:send": L2}
    with patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher):
        first, _ = await arun_guard(_mcp_call(), ctx, [], stored=lines)
        assert first is None and ctx.consumed_grant is not None
        other, _ = await arun_guard(_mcp_call(), ctx, [], stored=lines)  # equal params, another object
    assert other is not None and hold_kind(other) == "held"
    assert ctx.consumed_grant is None


@pytest.mark.asyncio
async def test_an_approved_non_mcp_tool_with_no_params_runs_once_and_leaves_no_grant_22283():
    """No second pass, so no grant: the next identical call has nothing to ride on and is held."""
    from unittest.mock import patch

    from services.ai_line_enforcement import shown_call_fingerprint

    _, dispatcher = _mcp_world()
    dispatcher.has_tool.return_value = False
    ctx = _ctx(approved_fingerprints=frozenset({shown_call_fingerprint("crm", {})}))
    with patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher):
        first, _ = await arun_guard({"name": "crm"}, ctx, [], stored=L2)
        second, _ = await arun_guard({"name": "crm"}, ctx, [], stored=L2)
    assert first is None and getattr(ctx, "consumed_grant", None) is None
    assert second is not None and hold_kind(second) == "held"


@pytest.mark.asyncio
async def test_an_approved_mcp_tool_with_no_params_runs_once_and_its_repeat_is_held_22283():
    from services.ai_line_enforcement import shown_call_fingerprint

    handler, dispatcher = _mcp_world()
    ctx = _ctx(
        approved_fingerprints=frozenset({shown_call_fingerprint("crm", {})}),
        consecutive_invalid_tool_calls=0,
        agent_context=None,
    )
    first = await _dispatch_mcp_call(handler, {"name": "crm"}, ctx, dispatcher, L2)
    second = await _dispatch_mcp_call(handler, {"name": "crm"}, ctx, dispatcher, L2)
    assert [m.type for m in first] == ["tool_result"]
    assert [hold_kind(m) for m in second] == ["held"]
    dispatcher.dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_registry_tool_shadowed_by_an_earlier_route_leaves_no_grant_for_its_param_less_repeat_22283():
    """`delegate` routes before MCP, so a registry tool of that name never gets a second pass to spend a grant."""
    from unittest.mock import patch

    from services.ai_line_enforcement import shown_call_fingerprint

    handler, dispatcher = _mcp_world()
    ctx = _ctx(
        approved_fingerprints=frozenset({shown_call_fingerprint("delegate", {})}),
        consecutive_invalid_tool_calls=0,
        agent_context=None,
    )

    async def _delegate(*_a, **_k):
        return
        yield  # an async generator that yields nothing: the earlier route handled the call

    with patch.object(type(handler), "_handle_delegate_tool", _delegate):
        first = await _dispatch_mcp_call(handler, {"name": "delegate"}, ctx, dispatcher, L2)
        second = await _dispatch_mcp_call(handler, {"name": "delegate"}, ctx, dispatcher, L2)
    assert first == []  # ran once, on the yes
    assert [hold_kind(m) for m in second] == ["held"]  # the repeat is held, not run on the old yes
    dispatcher.dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_registry_read_error_after_the_yes_is_consumed_holds_the_call_at_the_mcp_pass_22283(caplog):
    """`has_tool` raising at the grant fails closed: no crash, no grant, the second pass holds the call."""
    handler, dispatcher = _mcp_world()
    dispatcher.has_tool.side_effect = RuntimeError("registry down")
    ctx = _approved_mcp_ctx()
    with caplog.at_level("WARNING"):
        messages = await _dispatch_mcp_call(handler, _mcp_call(), ctx, dispatcher, {"crm:send": L2})
    assert [hold_kind(m) for m in messages] == ["held"]
    dispatcher.dispatch.assert_not_awaited()
    assert ctx.approved_fingerprints == frozenset()  # the yes was consumed at the seam
    assert getattr(ctx, "consumed_grant", None) is None
    assert "registry unreadable while granting" in caplog.text


@pytest.mark.asyncio
async def test_a_param_less_approved_call_gets_a_params_object_its_mcp_copy_shares_22283():
    from unittest.mock import patch

    import chat_workflow.tool_handler as th
    from services.ai_line_enforcement import shown_call_fingerprint

    handler, dispatcher = _mcp_world()
    ctx = _ctx(
        approved_fingerprints=frozenset({shown_call_fingerprint("crm", {})}),
        consecutive_invalid_tool_calls=0,
        agent_context=None,
    )
    seen: list = []
    real = th.enforce_ai_line

    async def _spy(tool_call, *args, **kwargs):
        seen.append(tool_call)
        return await real(tool_call, *args, **kwargs)

    call = {"name": "crm"}
    with patch.object(th, "enforce_ai_line", _spy):
        messages = await _dispatch_mcp_call(handler, call, ctx, dispatcher, L2)
    assert [m.type for m in messages] == ["tool_result"]
    assert isinstance(call["params"], dict) and call["params"] == {}
    seam_seen, mcp_seen = seen
    assert seam_seen is call and mcp_seen is not call
    assert mcp_seen["params"] is call["params"]
