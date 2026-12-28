# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Task Executor - Routes tasks to appropriate handlers

This module implements the Strategy Pattern for task execution,
dramatically reducing nesting depth and improving maintainability.

Issue #322: Updated to use TaskExecutionContext for cleaner handler interface.
"""

from typing import TYPE_CHECKING, Any, Dict

from autobot_shared.models.task_result import task_error
from models.task_context import TaskExecutionContext

from .communication_handlers import (
    AskUserCommandApprovalHandler,
    AskUserForManualHandler,
    RespondConversationallyHandler,
)
from .gui_handlers import (
    GUIBringWindowToFrontHandler,
    GUIClickElementHandler,
    GUIMoveMouseHandler,
    GUIReadTextFromRegionHandler,
    GUITypeTextHandler,
)
from .knowledge_base_handlers import (
    KBAddFileHandler,
    KBSearchHandler,
    KBStoreFactHandler,
)
from .llm_handlers import LLMChatCompletionHandler
from .shell_handlers import ExecuteShellCommandHandler
from .system_handlers import (
    SystemExecuteCommandHandler,
    SystemGetProcessInfoHandler,
    SystemListServicesHandler,
    SystemManageServiceHandler,
    SystemQueryInfoHandler,
    SystemTerminateProcessHandler,
    WebFetchHandler,
)

if TYPE_CHECKING:
    from worker_node import WorkerNode
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def submitter_metadata(task_payload: Dict[str, Any]) -> Dict[str, Any]:
    """The submitter identity of a task: ``user_id`` / ``org_id`` from the envelope, beside ``user_role``.

    Read from the task's top level, the same trust level as ``user_role`` that
    ``WorkerNode.execute_task`` already authorises on; never from the handler's own ``metadata``
    payload, which is the LLM's. The envelope is self-asserted: any holder of the Redis password can publish
    to ``orchestrator_tasks`` and name any user, so the identity is as trustworthy as that password (#20183).
    A task submitted without a user (a schedule or system origin) gets
    no ``user_id``, and a KB write handler refuses it (#19517).
    """
    return {key: str(task_payload[key]) for key in ("user_id", "org_id") if task_payload.get(key)}


class TaskExecutor:
    """
    Routes task execution to appropriate handlers using Strategy Pattern.

    This replaces the deeply nested if/elif chain in execute_task with a
    clean, maintainable routing system.
    """

    def __init__(self, worker: "WorkerNode"):
        """
        Initialize the TaskExecutor with all task handlers.

        Args:
            worker: The WorkerNode instance providing module access
        """
        self.worker = worker

        # Register all task handlers - Strategy Pattern dispatch table
        self.handlers = {
            # LLM tasks
            "llm_chat_completion": LLMChatCompletionHandler(),
            # Knowledge base tasks
            "kb_add_file": KBAddFileHandler(),
            "kb_search": KBSearchHandler(),
            "kb_store_fact": KBStoreFactHandler(),
            # Shell command tasks
            "execute_shell_command": ExecuteShellCommandHandler(),
            # GUI automation tasks
            "gui_click_element": GUIClickElementHandler(),
            "gui_read_text_from_region": GUIReadTextFromRegionHandler(),
            "gui_type_text": GUITypeTextHandler(),
            "gui_move_mouse": GUIMoveMouseHandler(),
            "gui_bring_window_to_front": GUIBringWindowToFrontHandler(),
            # System integration tasks
            "system_query_info": SystemQueryInfoHandler(),
            "system_list_services": SystemListServicesHandler(),
            "system_manage_service": SystemManageServiceHandler(),
            "system_execute_command": SystemExecuteCommandHandler(),
            "system_get_process_info": SystemGetProcessInfoHandler(),
            "system_terminate_process": SystemTerminateProcessHandler(),
            "web_fetch": WebFetchHandler(),
            # Communication tasks
            "respond_conversationally": RespondConversationallyHandler(),
            "ask_user_for_manual": AskUserForManualHandler(),
            "ask_user_command_approval": AskUserCommandApprovalHandler(),
        }

        logger.info(f"TaskExecutor initialized with {len(self.handlers)} task handlers")

    def _handle_execution_error(
        self,
        error: Exception,
        ctx: TaskExecutionContext,
        task_type: str,
    ) -> Dict[str, Any]:
        """Handle unexpected errors during task handler execution.

        Logs the error, records audit trail, and returns error response.

        Issue #620.

        Args:
            error: The exception that occurred
            ctx: Task execution context for audit logging
            task_type: Type of task that failed

        Returns:
            Dict with error status and message. Issue #620.
        """
        error_msg = f"Handler execution error: {str(error)}"
        logger.error("Task %s failed: %s", ctx.task_id, error_msg, exc_info=True)

        ctx.audit_log(
            f"execute_task_{task_type}",
            "failure",
            {
                "payload": ctx.task_payload,
                "error": str(error),
            },
        )

        return task_error(error_msg)

    async def execute(
        self,
        task_payload: Dict[str, Any],
        user_role: str,
        task_id: str,
    ) -> Dict[str, Any]:
        """
        Execute a task by routing to the appropriate handler.

        Issue #322: Updated to use TaskExecutionContext.

        Args:
            task_payload: Task data including type and parameters
            user_role: User role for audit logging
            task_id: Unique task identifier

        Returns:
            Dict with status, message, and any result data
        """
        task_type = task_payload.get("type")

        # Look up the appropriate handler
        handler = self.handlers.get(task_type)

        if not handler:
            logger.warning("Unknown task type: %s", task_type)
            return task_error(f"Unsupported task type: {task_type}")

        # Issue #322: Create context object to eliminate data clump pattern
        ctx = TaskExecutionContext(
            worker=self.worker,
            task_payload=task_payload,
            user_role=user_role,
            task_id=task_id,
            metadata=submitter_metadata(task_payload),
        )

        # Delegate to the handler with context
        try:
            result = await handler.execute(ctx)
            return result
        except KeyError as e:
            # Missing required parameter
            logger.error("Task %s failed - missing required parameter: %s", task_id, e)
            return task_error("Missing required parameter")
        except Exception as e:
            return self._handle_execution_error(e, ctx, task_type)

    def register_handler(self, task_type: str, handler):
        """
        Register a new task handler.

        This allows for easy extension with new task types without
        modifying the core executor logic.

        Args:
            task_type: The task type string
            handler: TaskHandler instance
        """
        self.handlers[task_type] = handler
        logger.info("Registered handler for task type: %s", task_type)

    def get_supported_task_types(self):
        """
        Get a list of all supported task types.

        Returns:
            List of task type strings
        """
        return list(self.handlers.keys())
