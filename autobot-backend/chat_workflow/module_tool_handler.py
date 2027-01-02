# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Running a chat tool that a module adds (#11501), moved out of ``tool_handler`` in #23842.

The tools come from the ``chat.tool_*`` connection points; today they are Company OS's work-object tools, which
keeps the method's historical name.
"""

from __future__ import annotations

import json
from typing import Any

from async_chat_workflow import WorkflowMessage
from autobot_shared.ai_lines import VERIFIED_COMPANY_KEY, VERIFIED_USER_KEY
from autobot_shared.auth.permissions import Permission
from autobot_shared.logging_manager import get_logger
from chat_workflow.tool_dispatch_guards import llc_scope_error
from chat_workflow.tool_permission_gate import permission_denial
from chat_workflow.turn_marks import finish_write
from module_connections import CHAT_TOOL_DISPATCH, CHAT_TOOL_ERROR, connections

logger = get_logger(__name__)


def _failed(tool_name: str, content: str, error: str, execution_results: list[dict[str, Any]]) -> WorkflowMessage:
    """Record a failed module tool call and build the message the model reads."""
    execution_results.append({"tool": tool_name, "status": "error", "error": error})
    return WorkflowMessage(type="error", content=content, metadata={"tool": tool_name, "error": True})


async def _run_module_tool(
    tool_name: str, params: dict, company_id: Any, user_id: Any, execution_results: list[dict[str, Any]]
) -> WorkflowMessage:
    """Dispatch one module tool and turn its outcome, success or failure, into a message."""
    try:
        dispatch = connections.require(CHAT_TOOL_DISPATCH)
        result = await finish_write(dispatch(tool_name, params, company_id, user_id), tool_name)  # #16805
        # #14284: `output` must stay a str — the offload adapter (spill_execution_results) type-guards on str
        # before it looks at a key, so a raw dict here silently defeated it. Serialise at the producer.
        output_text = json.dumps(result, default=str, ensure_ascii=False)
        execution_results.append({"tool": tool_name, "status": "success", "output": output_text})
        entity, entity_id = result.get("entity_type", "item"), result.get("entity_id")
        summary = f"Done ({entity})" + (f" [{entity_id}]" if entity_id else "")
        metadata = {"tool": tool_name, "status": "success", "result": result}
        return WorkflowMessage(type="command_output", content=summary, metadata=metadata)
    except connections.provider(CHAT_TOOL_ERROR) or () as exc:
        return _failed(tool_name, f"{tool_name}: {exc}", str(exc), execution_results)
    except Exception as exc:  # noqa: BLE001 — surface any service error to the LLM, don't crash the turn
        logger.error("[#11501] LLC tool %s failed: %s", tool_name, exc)
        return _failed(tool_name, f"{tool_name} failed: {exc}", str(exc), execution_results)


class ModuleToolMixin:
    """The module-tool branch of ``ToolHandlerMixin``."""

    async def _handle_llc_tool(
        self, tool_name, tool_call, execution_results, ctx, session_id: str = "", role: str = "user"
    ):
        """Dispatch an LLC work-object tool company-scoped (#11501).

        company_id is the AUTHENTICATED company (``verified_company_id``), never the request context's own
        ``company_id`` claim; without one the tool is refused (#18430). A missing/invalid context surfaces as a
        tool error the LLM can react to, rather than a crash.

        #14491: every LLC tool mutates company-scoped work objects (the dispatch has no RBAC check of its
        own), so ``Permission.WORKFLOW_CREATE`` -- the permission this system already uses for "create/mutate
        a unit of work", held by admin/operator/editor, withheld from analyst/user/readonly -- is declared at
        BEFORE_TOOL_EXECUTE. Denial returns before the dispatch is ever awaited.
        """
        params = tool_call.get("params", {}) or {}
        _cctx = ctx.context if ctx is not None and ctx.context else {}
        company_id = _cctx.get(VERIFIED_COMPANY_KEY)
        # #11501 review: actor for audit/authz comes from the authenticated chat
        # context, never from LLM-supplied params or the request's own claim.
        user_id = _cctx.get(VERIFIED_USER_KEY)

        denial = await permission_denial(
            tool_name, params, session_id, Permission.WORKFLOW_CREATE.value, role, execution_results
        )
        if denial is not None:
            yield denial
            return

        if (scope_msg := llc_scope_error(tool_name, company_id, execution_results)) is not None:
            yield scope_msg
            return

        yield await _run_module_tool(tool_name, params, company_id, user_id, execution_results)
