# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Workflow Messaging Module

Hands the automation service's notices to the builder over its session socket (``workflow_ws``).

A workflow's ``session_id`` comes from the request that created it, so it does not say who may read
the notice. A socket gets one only when the person who claimed it may read that workflow, by the
rule of its status routes and live channel (#24505). A frame carries what the builder shows and no
more: never command output or an error text.
"""

import asyncio
from typing import Any, Dict

from starlette.websockets import WebSocketState

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import DROP_NS_WORKFLOW_NOTICES, DROP_REASON_CLIENT_SEND_FAILED
from events.client_sender import CLIENT_SEND_TIMEOUT_S, WS_CLOSE_TRY_AGAIN_LATER, ClientSender
from type_defs.common import Metadata

from .models import WorkflowStepStatus
from .workflow_ownership import may_watch_workflow

logger = get_logger(__name__)


def _workflow_id(message: Metadata) -> str | None:
    return message.get("workflow_id") or (message.get("workflow") or {}).get("id")


def _frame(message: Metadata) -> Metadata:
    """The part of *message* the builder reads: kind and ids, plus what it puts on the screen."""
    kind = message.get("type")
    frame = {"type": kind, "workflow_id": _workflow_id(message)}
    if "step_id" in message:
        frame["step_id"] = message["step_id"]
    if kind == "step_confirmation_required":
        frame["step_data"] = {"description": message["step_data"]["description"]}
    elif kind == "step_rejected_by_judge":
        frame["reason"] = message.get("reason")
        frame["reason_code"] = message.get("reason_code")
        # #24553: what the builder words a skipped step's notice from
        frame.update({key: message[key] for key in ("step_name", "missing_steps") if key in message})
    elif kind == "workflow_plan_presented":
        frame["plan"] = message["plan"]  # the approval dialog shows it; the pending-approval route gives the same
    return frame


def unmet_prerequisite_notice(workflow: Any, step: Any) -> Metadata:
    """The notice for a step that will not run because a step it needs did not complete (#17979).

    It takes the message type of a step refused before it ran, which the builder
    shows with its reason.
    """
    done = {s.step_id for s in workflow.steps if s.status == WorkflowStepStatus.COMPLETED}
    names = {s.step_id: s.description for s in workflow.steps}
    unmet = [dep for dep in step.dependencies if dep not in done]
    missing = ", ".join(f"{dep} ({names.get(dep, 'unknown')})" for dep in unmet)
    return {
        "type": "step_rejected_by_judge",
        "workflow_id": workflow.workflow_id,
        "step_id": step.step_id,
        "reason": f"{step.step_id} ({step.description}) needs {missing}, which did not complete",  # older clients
        "reason_code": "prerequisite_not_completed",
        "step_name": step.description,
        "missing_steps": [names.get(dep, dep) for dep in unmet],
        "suggestions": [],
    }


class WorkflowMessenger:
    """Handles workflow messaging via WebSocket"""

    def __init__(self, manager: Any = None) -> None:
        """Initialize messenger; without the *manager* that holds the workflows, no notice is handed over."""
        # Terminal WebSocket sessions keyed by session_id
        self.terminal_sessions: Dict[str, Any] = {}
        self.session_owners: Dict[str, str] = {}  # who claimed each slot (#17009)
        self.session_principals: Dict[str, dict] = {}  # the authenticated claimant, checked per notice
        self._senders: Dict[str, tuple[Any, ClientSender]] = {}
        self._manager = manager

    def register_session(self, session_id: str, websocket: Any) -> None:
        """Register a WebSocket session"""
        self._forget_claim(session_id)  # nobody is named for this socket, so it is sent no notice
        self.terminal_sessions[session_id] = websocket
        logger.debug("Registered WebSocket session: %s", session_id)

    def claim_session(self, session_id: str, websocket: Any, owner: str, principal: dict | None = None) -> bool:
        """Register *websocket* as *owner*'s socket for *session_id*, unless another user holds it (#17009).

        The slot was a plain dict write, so any caller naming a session took it over
        and received that session's workflow messages. A slot is now its claimant's:
        the same user may reconnect over it, a different user is refused.
        """
        holder = self.session_owners.get(session_id)
        if session_id in self.terminal_sessions and holder not in (None, owner):
            logger.warning("Refused %s: workflow session %s belongs to another user", owner, session_id)
            return False
        self._forget_claim(session_id)
        self.terminal_sessions[session_id] = websocket
        self.session_owners[session_id] = owner
        if principal is not None:
            self.session_principals[session_id] = principal
        return True

    def release_session(self, session_id: str, websocket: Any) -> None:
        """Free *session_id*'s slot if *websocket* still holds it, so a stale socket never frees a newer one."""
        if self.terminal_sessions.get(session_id) is websocket:
            del self.terminal_sessions[session_id]
            self._forget_claim(session_id)

    def unregister_session(self, session_id: str) -> None:
        """Unregister a WebSocket session"""
        if session_id in self.terminal_sessions:
            del self.terminal_sessions[session_id]
            self._forget_claim(session_id)
            logger.debug("Unregistered WebSocket session: %s", session_id)

    def _forget_claim(self, session_id: str) -> None:
        self.session_owners.pop(session_id, None)
        self.session_principals.pop(session_id, None)
        held = self._senders.pop(session_id, None)
        if held is not None:
            held[1].cancel()

    async def send_message(self, session_id: str, message: Metadata) -> bool:
        """Hand a notice to the socket of *session_id*, if its holder may read the workflow (#24505).

        True means it is queued for a connected socket, not that it was read. It waits for no network
        send and raises nothing, so a notice that cannot be sent neither stops nor slows a run.
        """
        kind, workflow_id = message.get("type"), _workflow_id(message)
        try:
            handed_over = self._hand_over(session_id, workflow_id, message)
        except Exception as exc:
            logger.warning("Workflow notice %s of %s failed: %s", kind, workflow_id, type(exc).__name__)
            return False
        outcome = "handed over" if handed_over else "not sent"
        logger.info("Workflow notice %s of %s for session %s: %s", kind, workflow_id, session_id, outcome)
        return handed_over

    async def drain(self) -> None:
        """Wait until every queued notice has been handed to its socket (bounded per socket)."""
        await asyncio.gather(*(sender.drain() for _, sender in list(self._senders.values())))

    def _hand_over(self, session_id: str, workflow_id: str | None, message: Metadata) -> bool:
        socket = self.terminal_sessions.get(session_id)
        principal = self.session_principals.get(session_id)
        if socket is None or principal is None or not workflow_id:
            return False
        if may_watch_workflow(self._manager, workflow_id, principal) is not True:
            return False
        if getattr(socket, "client_state", None) == WebSocketState.DISCONNECTED:
            return False
        if self._sender(session_id, socket).enqueue(_frame(message)):
            return True
        fire_and_forget(self._drop(session_id, socket), name="workflow-notice-drop-client")
        return False

    def _sender(self, session_id: str, socket: Any) -> ClientSender:
        held = self._senders.get(session_id)
        if held is not None and held[0] is socket:
            return held[1]

        async def on_drop(_sender: ClientSender, _reason: str) -> None:
            await self._drop(session_id, socket)

        sender = ClientSender(
            socket.send_json,
            namespace=DROP_NS_WORKFLOW_NOTICES,
            failure_reason=DROP_REASON_CLIENT_SEND_FAILED,
            on_drop=on_drop,
        )
        self._senders[session_id] = (socket, sender)
        return sender

    async def _drop(self, session_id: str, socket: Any) -> None:
        """Free a stalled or broken socket's slot, then close it within the send timeout."""
        self.release_session(session_id, socket)
        try:
            await asyncio.wait_for(socket.close(code=WS_CLOSE_TRY_AGAIN_LATER), CLIENT_SEND_TIMEOUT_S)
        except Exception as exc:
            logger.debug("Closing a dropped workflow socket failed: %s", type(exc).__name__)
