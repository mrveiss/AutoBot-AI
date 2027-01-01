# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
from __future__ import annotations

"""
Unified Tool Registry

This module provides a centralized implementation of all tools used by both
the standard orchestrator and LangChain orchestrator, eliminating code
duplication.
"""

import asyncio
import time
import uuid
from typing import TYPE_CHECKING, Any, Dict, List

from tools.code_interpreter import execute_code
from tools.kb_read_tools import KnowledgeReadToolsMixin
from tools.kb_write_tools import KnowledgeWriteToolsMixin
from tools.self_model_tools import SelfModelToolsMixin
from tools.system_read_tools import SystemReadToolsMixin
from tools.tool_descriptions import ToolDescriptionsMixin

if TYPE_CHECKING:
    from knowledge_base import KnowledgeBase
    from worker_node import WorkerNode

from autobot_shared.auth.permissions import Permission, Role
from autobot_shared.logging_manager import get_logger
from autobot_shared.tool_spec import CATEGORY_WEB_RESEARCH, LOCATION_BACKEND, LOCATION_WORKER_TASK, declares_tool

logger = get_logger(__name__)

# Performance optimization: O(1) lookup for tool name matching (Issue #326)
EXECUTE_COMMAND_VARIANTS = {"executesystemcommand", "systemexecutecommand"}
QUERY_SYSTEM_INFO_VARIANTS = {"querysysteminformation", "systemqueryinfo"}
LIST_SERVICES_VARIANTS = {"listsystemservices", "systemlistservices"}
MANAGE_SERVICE_VARIANTS = {"manageservice", "systemmanageservice"}
GET_PROCESS_INFO_VARIANTS = {"getprocessinfo", "systemgetprocessinfo"}
TERMINATE_PROCESS_VARIANTS = {"terminateprocess", "systemterminateprocess"}


class ToolRegistry(
    KnowledgeReadToolsMixin, KnowledgeWriteToolsMixin, SelfModelToolsMixin, SystemReadToolsMixin, ToolDescriptionsMixin
):
    """Unified tool implementations for both orchestrator types (no duplication)."""

    def __init__(
        self,
        worker_node: "WorkerNode" | None = None,
        knowledge_base: "KnowledgeBase" | None = None,
    ):
        """Initialize the tool registry with required dependencies.

        Args:
            worker_node: Worker node for task execution; optional - the read-only
                system tools fall back to SystemIntegration without it (#22267)
            knowledge_base: Knowledge base for information retrieval
        """
        self.worker_node = worker_node
        self.knowledge_base = knowledge_base
        self.logger = get_logger(__name__)

    async def _resolve_knowledge_base(self) -> "KnowledgeBase | None":
        """Lazily resolve the knowledge base if not injected at construction (#13027).

        ``get_tool_registry = lazy_singleton(ToolRegistry)`` is constructed with
        no args by every call site (``services/llm_service.py``,
        ``api/image_generation.py``), so ``knowledge_base`` is permanently
        ``None`` via the constructor. Falling back to the shared async KB
        singleton makes the KB-search tools work regardless of construction
        order, instead of requiring a specific call site to inject it first.
        """
        if self.knowledge_base is not None:
            return self.knowledge_base
        from knowledge_factory import get_knowledge_base_async  # noqa: PLC0415

        self.knowledge_base = await get_knowledge_base_async()
        return self.knowledge_base

    def _generate_task_id(self) -> str:
        """Generate a unique task ID."""
        return str(uuid.uuid4())

    def _create_base_task(self, task_type: str) -> Dict[str, Any]:
        """Create a base task dictionary with common fields."""
        return {
            "task_id": self._generate_task_id(),
            "type": task_type,
            # RBAC role, not a chat message role: worker_node reads this in
            # _validate_user_role / _check_task_permission. The guard suggests
            # CategoryDefaults.ROLE_USER, which is the chat vocabulary and
            # happens to hold the same string — using it here would tie an
            # authorization decision to a presentation constant.
            "user_role": Role.USER.value,
            "timestamp": time.time(),
        }

    async def _execute_worker_task(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute a task via the worker node.

        Args:
            task: Task dictionary to execute

        Returns:
            Task execution result
        """
        if not self.worker_node:
            return {"status": "error", "message": "Worker node not available"}

        try:
            result = await self.worker_node.execute_task(task)
            return result
        except Exception as e:
            self.logger.error("Error executing task %s: %s", task.get("task_id"), e)
            return {"status": "error", "message": "Task execution failed"}

    # System Integration Tools

    @declares_tool("system", LOCATION_WORKER_TASK, Permission.SHELL_EXECUTE, prompt_rank=0, in_chat=False)
    async def execute_system_command(self, command: str) -> Dict[str, Any]:
        """Execute a system command."""
        task = self._create_base_task("system_execute_command")
        task["command"] = command

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "execute_system_command",
            "tool_args": {"command": command},
            "result": result.get("output", result.get("message", "Command executed")),
            "status": result.get("status", "success"),
        }

    @declares_tool("conversation", LOCATION_BACKEND, None, listed=False, flag_gated=True)
    async def read_spilled_output(self, anchor: str, offset: int = 0, limit: int | None = None) -> Dict[str, Any]:
        """Read a window of a tool output that was spilled out of context (#13754).

        #13692 step 1 writes oversized tool results aside and leaves a bounded
        excerpt plus an anchor in context. The excerpt's note tells the model to
        call this tool — so until it is *dispatchable*, the instruction names a
        capability the agent cannot invoke, which is worse than saying nothing.

        Scoped to the run bound by the agent loop, never to an argument. The
        anchor carries its owning run id in plaintext, so a ``task_id``
        parameter let any holder of an anchor read the run it came from by
        echoing back the id inside it (#13865).

        Returns a window rather than the whole artifact — handing back the full
        output would undo the offload. Page with *offset* while ``has_more``.
        """
        from agent_loop.tool_output_spill import read_spilled_window

        window = read_spilled_window(anchor, offset=offset, limit=limit)
        return {
            "tool_name": "read_spilled_output",
            "tool_args": {"anchor": anchor, "offset": offset, "limit": limit},
            "result": window,
            "status": "success" if window.get("found") else "not_found",
        }

    @declares_tool("system", LOCATION_WORKER_TASK, None, requires=("systemctl",), prompt_rank=3, in_chat=False)
    async def manage_service(self, service_name: str, action: str) -> Dict[str, Any]:
        """Manage a system service."""
        task = self._create_base_task("system_manage_service")
        task["service_name"] = service_name
        task["action"] = action

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "manage_service",
            "tool_args": {"service_name": service_name, "action": action},
            "result": result.get(
                "output",
                result.get("message", f"Service {service_name} {action} completed"),
            ),
            "status": result.get("status", "success"),
        }

    @declares_tool("system", LOCATION_WORKER_TASK, None, prompt_rank=4, in_chat=False)
    async def get_process_info(self, process_name: str | None = None, pid: str | None = None) -> Dict[str, Any]:
        """Get process information."""
        task = self._create_base_task("system_get_process_info")
        if process_name:
            task["process_name"] = process_name
        if pid:
            task["pid"] = pid

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "get_process_info",
            "tool_args": {"process_name": process_name, "pid": pid},
            "result": result.get("output", result.get("message", "Process info retrieved")),
            "status": result.get("status", "success"),
        }

    @declares_tool("system", LOCATION_WORKER_TASK, None, prompt_rank=5, in_chat=False)
    async def terminate_process(self, pid: str) -> Dict[str, Any]:
        """Terminate a process by PID."""
        task = self._create_base_task("system_terminate_process")
        task["pid"] = pid

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "terminate_process",
            "tool_args": {"pid": pid},
            "result": result.get("output", result.get("message", f"Process {pid} terminated")),
            "status": result.get("status", "success"),
        }

    @declares_tool("web", LOCATION_WORKER_TASK, None, prompt_rank=6, in_chat=False)
    async def web_fetch(self, url: str) -> Dict[str, Any]:
        """Fetch content from a web URL."""
        task = self._create_base_task("web_fetch")
        task["url"] = url

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "web_fetch",
            "tool_args": {"url": url},
            "result": result.get("output", result.get("message", "Web content fetched")),
            "status": result.get("status", "success"),
        }

    # Issue #7509: Web research tools — direct internal dispatch via web_fetch package.

    @declares_tool("web", LOCATION_BACKEND, None, prompt_rank=25, in_chat=False)
    async def content_reach(self, source: str, query: str = "", url: str = "", limit: int = 5) -> Dict[str, Any]:
        """Fetch external content via a Content Reach source chain (#10932)."""
        from content_reach.base import BackendError, ContentRequest
        from content_reach.registry import get_content_source_registry

        args: Dict[str, Any] = {"source": source, "query": query, "url": url}
        # C3 belt-and-suspenders: SSRF-guard any explicit URL before dispatching.
        if url:
            try:
                from content_reach._url_guard import ensure_public_url

                await ensure_public_url(url)
            except BackendError as guard_exc:
                return {
                    "tool_name": "content_reach",
                    "tool_args": args,
                    "result": f"Blocked: {guard_exc}",
                    "status": "error",
                }
        try:
            req = ContentRequest(query=query, url=url, source=source, limit=limit)
            result = await get_content_source_registry().fetch(source, req)
            if not result.success:
                return {
                    "tool_name": "content_reach",
                    "tool_args": args,
                    "result": f"No content: {result.metadata.get('error', 'unknown')}",
                    "status": "error",
                }
            header = f"## {source} via {result.backend_used}" + (f" ({result.url})" if result.url else "")
            return {
                "tool_name": "content_reach",
                "tool_args": args,
                "result": f"{header}\n\n{result.text or '*(no content)*'}",
                "status": "success",
            }
        except Exception as exc:
            self.logger.error("content_reach failed for %s: %s", source, exc)
            return {"tool_name": "content_reach", "tool_args": args, "result": f"Error: {exc}", "status": "error"}

    @declares_tool(CATEGORY_WEB_RESEARCH, LOCATION_BACKEND, Permission.KNOWLEDGE_READ, prompt_rank=21)
    async def scrape_url(self, url: str, render: str = "auto") -> Dict[str, Any]:
        """Fetch a URL and return its markdown content."""
        from web_fetch import RenderMode, WebFetcher

        try:
            fetch_result = await WebFetcher.fetch(url, render=RenderMode(render))
            if not fetch_result.success:
                return {
                    "tool_name": "scrape_url",
                    "tool_args": {"url": url},
                    "result": f"Fetch failed: {fetch_result.error_code}",
                    "status": "error",
                }
            title = f"# {fetch_result.title}\n\n" if fetch_result.title else ""
            header = f"## Scraped: {url} (status {fetch_result.status_code}, source: {fetch_result.source})\n\n"
            return {
                "tool_name": "scrape_url",
                "tool_args": {"url": url},
                "result": header + title + (fetch_result.markdown or "*(no content)*"),
                "status": "success",
            }
        except Exception as exc:
            self.logger.error("scrape_url failed for %s: %s", url, exc)
            return {"tool_name": "scrape_url", "tool_args": {"url": url}, "result": f"Error: {exc}", "status": "error"}

    @declares_tool(CATEGORY_WEB_RESEARCH, LOCATION_BACKEND, Permission.KNOWLEDGE_WRITE, prompt_rank=22)
    async def crawl_site(
        self,
        seed_urls: List[str],
        max_depth: int = 1,
        max_pages: int = 100,
        respect_robots: bool = True,
        ingest: bool = False,
        same_origin: bool = True,
    ) -> Dict[str, Any]:
        """BFS crawl seed URLs and return a markdown index of fetched pages."""
        from chat_workflow.tool_handler import _format_crawl_results
        from knowledge.connectors.claim import ingest_note, new_tally
        from knowledge.connectors.models import ConnectorConfig
        from knowledge.connectors.web_crawler import WebCrawlerConnector
        from knowledge.write_scope import agent_write_scope

        try:
            cfg = ConnectorConfig(
                connector_id="registry_crawl",
                connector_type="web_crawler",
                name="registry_crawl",
                config={"urls": seed_urls},
            )
            connector = WebCrawlerConnector(cfg)
            tally = new_tally("registry_crawl")
            with agent_write_scope():  # #18122: ingested pages are the turn's user's own, never an admin's
                results = await connector.crawl(
                    seed_urls, max_depth, max_pages, respect_robots, ingest, same_origin, sync_result=tally
                )
            return {
                "tool_name": "crawl_site",
                "tool_args": {"seed_urls": seed_urls},
                "result": _format_crawl_results(seed_urls, results) + ingest_note(tally, ingest),
                "status": "success",
            }
        except Exception as exc:
            self.logger.error("crawl_site failed: %s", exc)
            return {
                "tool_name": "crawl_site",
                "tool_args": {"seed_urls": seed_urls},
                "result": f"Error: {exc}",
                "status": "error",
            }

    @declares_tool(CATEGORY_WEB_RESEARCH, LOCATION_BACKEND, Permission.KNOWLEDGE_READ, prompt_rank=23)
    async def map_site(self, domain: str, max_urls: int = 500, respect_robots: bool = True) -> Dict[str, Any]:
        """Discover URLs for a domain via sitemap.xml or BFS crawl fallback."""
        from chat_workflow.tool_handler import _format_map_results
        from web_fetch.site_mapper import SiteMapper

        try:
            site_result = await SiteMapper.map_site(domain, max_urls=max_urls, respect_robots=respect_robots)
            return {
                "tool_name": "map_site",
                "tool_args": {"domain": domain},
                "result": _format_map_results(site_result),
                "status": "success",
            }
        except Exception as exc:
            self.logger.error("map_site failed for %s: %s", domain, exc)
            return {
                "tool_name": "map_site",
                "tool_args": {"domain": domain},
                "result": f"Error: {exc}",
                "status": "error",
            }

    @declares_tool(CATEGORY_WEB_RESEARCH, LOCATION_BACKEND, Permission.KNOWLEDGE_READ, prompt_rank=24)
    async def extract_structured_data(self, url: str, schema: Dict[str, Any], render: str = "auto") -> Dict[str, Any]:
        """Extract structured data from a URL using a JSON Schema and LLM."""
        import json

        from web_fetch.extractors import extract_url

        try:
            result = await extract_url(url=url, schema=schema, render=render)
            json_str = json.dumps(result["data"], indent=2, ensure_ascii=False)
            return {
                "tool_name": "extract_structured_data",
                "tool_args": {"url": url},
                "result": f"## Extracted data from {url}\n\n```json\n{json_str}\n```",
                "status": "success",
            }
        except Exception as exc:
            self.logger.error("extract_structured_data failed for %s: %s", url, exc)
            return {
                "tool_name": "extract_structured_data",
                "tool_args": {"url": url},
                "result": f"Error: {exc}",
                "status": "error",
            }

    # Knowledge Base write tools: tools/kb_write_tools.py (#19517)

    # GUI Automation Tools

    @declares_tool("gui", LOCATION_WORKER_TASK, None, prompt_rank=13, in_chat=False)
    async def type_text(self, text: str) -> Dict[str, Any]:
        """Type text into the active window."""
        task = self._create_base_task("gui_type_text")
        task["text"] = text

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "type_text",
            "tool_args": {"text": text},
            "result": result.get("output", result.get("message", f"Typed text: {text}")),
            "status": result.get("status", "success"),
        }

    @declares_tool("gui", LOCATION_WORKER_TASK, None, prompt_rank=14, in_chat=False)
    async def click_element(self, image_path: str) -> Dict[str, Any]:
        """Click on a GUI element by image."""
        task = self._create_base_task("gui_click_element")
        task["image_path"] = image_path

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "click_element",
            "tool_args": {"image_path": image_path},
            "result": result.get(
                "output",
                result.get("message", f"Clicked element: {image_path}"),
            ),
            "status": result.get("status", "success"),
        }

    @declares_tool("gui", LOCATION_WORKER_TASK, None, requires=("xdotool",), prompt_rank=15, in_chat=False)
    async def bring_window_to_front(self, window_title: str) -> Dict[str, Any]:
        """Bring a window to the front."""
        task = self._create_base_task("gui_bring_window_to_front")
        # Issue #12070: key must be "app_title" — GUIBringWindowToFrontHandler
        # (task_handlers/gui_handlers.py) requires that key, not "window_title".
        task["app_title"] = window_title

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "bring_window_to_front",
            "tool_args": {"window_title": window_title},
            "result": result.get(
                "output",
                result.get("message", f"Brought window to front: {window_title}"),
            ),
            "status": result.get("status", "success"),
        }

    @declares_tool("gui", LOCATION_WORKER_TASK, None, requires=("tesseract",), prompt_rank=16, in_chat=False)
    async def read_text_from_region(self, x: int, y: int, width: int, height: int) -> Dict[str, Any]:
        """OCR-read text from a screen region (Issue #12070)."""
        task = self._create_base_task("gui_read_text_from_region")
        task["x"] = x
        task["y"] = y
        task["width"] = width
        task["height"] = height

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "read_text_from_region",
            "tool_args": {"x": x, "y": y, "width": width, "height": height},
            "result": result.get("text", result.get("message", "")),
            "status": result.get("status", "success"),
        }

    @declares_tool("gui", LOCATION_WORKER_TASK, None, prompt_rank=17, in_chat=False)
    async def move_mouse(self, x: int, y: int, duration: float = 0.0) -> Dict[str, Any]:
        """Move the mouse cursor to the specified coordinates (Issue #12070)."""
        task = self._create_base_task("gui_move_mouse")
        task["x"] = x
        task["y"] = y
        task["duration"] = duration

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "move_mouse",
            "tool_args": {"x": x, "y": y, "duration": duration},
            "result": result.get(
                "output",
                result.get("message", f"Moved mouse to ({x}, {y})"),
            ),
            "status": result.get("status", "success"),
        }

    # User Interaction Tools

    @declares_tool("conversation", LOCATION_WORKER_TASK, None, prompt_rank=18, in_chat=False)
    async def ask_user_for_manual(self, program_name: str, question_text: str) -> Dict[str, Any]:
        """Ask user for manual information."""
        task = self._create_base_task("ask_user_for_manual")
        task["program_name"] = program_name
        task["question_text"] = question_text

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "ask_user_for_manual",
            "tool_args": {
                "program_name": program_name,
                "question_text": question_text,
            },
            "result": result.get("output", result.get("message", "User manual request sent")),
            "status": result.get("status", "success"),
        }

    @declares_tool("conversation", LOCATION_WORKER_TASK, None, prompt_rank=19, in_chat=False)
    async def respond_conversationally(self, response_text: str) -> Dict[str, Any]:
        """Respond conversationally to the user."""
        task = self._create_base_task("respond_conversationally")
        task["response_text"] = response_text

        result = await self._execute_worker_task(task)
        return {
            "tool_name": "respond_conversationally",
            "tool_args": {"response_text": response_text},
            "result": result.get("output", result.get("message", response_text)),
            "status": result.get("status", "success"),
            "response_text": response_text,
        }

    @declares_tool("code", LOCATION_BACKEND, None, name="code_interpreter", prompt_rank=20, in_chat=False)
    async def execute_code_tool(self, code: str, timeout_seconds: int = 30) -> Dict[str, Any]:
        """Execute Python code in a sandboxed subprocess and return stdout/stderr."""
        result = await asyncio.to_thread(execute_code, code, timeout_seconds=timeout_seconds)
        return {
            "tool_name": "code_interpreter",
            "tool_args": {"code": code, "timeout_seconds": timeout_seconds},
            "result": result,
            "status": "success" if result["exit_code"] == 0 else "error",
        }

    # Tool Name Mapping for Compatibility (Issue #315 - Dispatch Table Pattern)

    def _get_system_tool_handler(self, tool_name: str):
        """Handler for a system-tool name variant, or None (helper of :meth:`_get_tool_handler`, Issue #326)."""
        if tool_name in EXECUTE_COMMAND_VARIANTS:
            return lambda args: self.execute_system_command(args.get("command", ""))
        if tool_name in QUERY_SYSTEM_INFO_VARIANTS:
            return lambda args: self.query_system_information()
        if tool_name in LIST_SERVICES_VARIANTS:
            return lambda args: self.list_system_services()
        if tool_name in MANAGE_SERVICE_VARIANTS:
            return lambda args: self.manage_service(args.get("service_name", ""), args.get("action", ""))
        if tool_name in GET_PROCESS_INFO_VARIANTS:
            return lambda args: self.get_process_info(args.get("process_name"), args.get("pid"))
        if tool_name in TERMINATE_PROCESS_VARIANTS:
            return lambda args: self.terminate_process(args.get("pid", ""))
        return None

    def _get_tool_handler(self, tool_name: str, user_id: str | None = None):
        """Get tool handler function for normalized tool name (Issue #315)."""
        system_handler = self._get_system_tool_handler(tool_name)  # O(1) variant lookup first
        if system_handler:
            return system_handler

        # Single-name tools dispatch table
        dispatch = {
            # #13754: without this entry execute_tool returns "Unknown tool",
            # while the spill excerpt still instructs the model to call it.
            "readspilledoutput": lambda args: self.read_spilled_output(
                args.get("anchor", ""),
                args.get("offset", 0),
                args.get("limit"),
            ),
            "webfetch": lambda args: self.web_fetch(args.get("url", "")),
            "searchknowledgebase": lambda args: self.search_knowledge_base(
                args.get("query", ""), args.get("n_results", 5), user_id
            ),
            "addfiletoknowledgebase": lambda args: self.add_file_to_knowledge_base(
                args.get("file_path", ""),
                args.get("file_type", ""),
                args.get("metadata"),
            ),
            "storefact": lambda args: self.store_fact(args.get("content", ""), args.get("metadata")),
            "getfact": lambda args: self.get_fact(args.get("fact_id"), args.get("query"), user_id),
            "queryselfmodel": lambda args: self.query_self_model(args, user_id),
            "typetext": lambda args: self.type_text(args.get("text", "")),
            "clickelement": lambda args: self.click_element(args.get("image_path", "")),
            "bringwindowtofront": lambda args: self.bring_window_to_front(args.get("window_title", "")),
            "readtextfromregion": lambda args: self.read_text_from_region(
                args.get("x", 0), args.get("y", 0), args.get("width", 0), args.get("height", 0)
            ),
            "movemouse": lambda args: self.move_mouse(args.get("x", 0), args.get("y", 0), args.get("duration", 0.0)),
            "askuserformanual": lambda args: self.ask_user_for_manual(
                args.get("program_name", ""), args.get("question_text", "")
            ),
            "respondconversationally": lambda args: self.respond_conversationally(args.get("response_text", "")),
            "codeinterpreter": lambda args: self.execute_code_tool(
                args.get("code", ""), args.get("timeout_seconds", 30)
            ),
            # Issue #7509: Web research tools
            "scrapeurl": lambda args: self.scrape_url(args.get("url", ""), args.get("render", "auto")),
            # #10932: Unified content_reach gateway
            "contentreach": lambda args: self.content_reach(
                args.get("source", ""),
                args.get("query", ""),
                args.get("url", ""),
                args.get("limit", 5),
            ),
            "crawlsite": lambda args: self.crawl_site(
                args.get("seed_urls", []),
                args.get("max_depth", 1),
                args.get("max_pages", 100),
                args.get("respect_robots", True),
                args.get("ingest", False),
                args.get("same_origin", True),
            ),
            "mapsite": lambda args: self.map_site(
                args.get("domain", ""),
                args.get("max_urls", 500),
                args.get("respect_robots", True),
            ),
            "extractstructureddata": lambda args: self.extract_structured_data(
                args.get("url", ""),
                args.get("schema", {}),
                args.get("render", "auto"),
            ),
        }
        return dispatch.get(tool_name)

    async def _try_sdk_dispatch(self, tool_name: str, tool_args: Dict[str, Any]) -> Dict[str, Any] | None:
        """Attempt to dispatch via ToolSDKRegistry.

        Returns None if the tool is not registered in the SDK registry so the
        caller can fall through to the legacy dispatch table.

        Args:
            tool_name: Raw tool name (not normalised).
            tool_args: Argument dict to pass to the tool.

        Returns:
            Serialisable result dict on success/failure, or None if the tool
            is not in the SDK registry.
        """
        try:
            # Imported by the fully-qualified path (#14373), not the bare
            # ``tool_sdk`` name: get_tool_registry() returns a module-level
            # singleton, and reaching it through a second import identity
            # would return an independently empty registry instead of the
            # real one.
            from autobot_shared.tool_sdk.registry import ToolNotFoundError  # noqa: PLC0415
            from autobot_shared.tool_sdk.registry import get_tool_registry as _get_sdk_registry  # noqa: PLC0415

            registry = _get_sdk_registry()
            # Probe registry without instantiating — raises ToolNotFoundError if absent
            try:
                registry.get(tool_name)
            except ToolNotFoundError:
                return None

            # Tool is registered; execute via the registry (handles validation + timing)
            from autobot_shared.tool_sdk.base import ToolPermission  # noqa: PLC0415

            result = await registry.execute(
                tool_name,
                tool_args,
                caller_permission=ToolPermission.SYSTEM,
            )
            return {
                "tool_name": tool_name,
                "tool_args": tool_args,
                "result": result.data if result.success else result.error,
                "status": "success" if result.success else "error",
            }
        except Exception as exc:
            self.logger.error("SDK tool dispatch failed for '%s': %s", tool_name, exc, exc_info=True)
            return None

    async def execute_tool(
        self, tool_name: str, tool_args: Dict[str, Any], user_id: str | None = None
    ) -> Dict[str, Any]:
        """Execute a tool by name with arguments.

        Checks ToolSDKRegistry first for schema-validated tools registered via
        the Tool SDK (#3009), then falls back to the legacy dispatch table.
        This method provides a unified interface for both orchestrators to call
        tools using string names and arguments. ``user_id`` is the user the tool runs for (#16665);
        KB tools read only what that user may see, and none without one.
        """
        # Try SDK-registered tools first (#3009)
        sdk_result = await self._try_sdk_dispatch(tool_name, tool_args)
        if sdk_result is not None:
            return sdk_result

        # Normalize tool name variations
        normalized_name = tool_name.lower().replace("_", "").replace("-", "")

        # Get handler from dispatch table (Issue #315 - depth 16 -> 1)
        handler = self._get_tool_handler(normalized_name, user_id)

        if handler:
            return await handler(tool_args)

        # Fallback for unknown tools
        return {
            "tool_name": tool_name,
            "tool_args": tool_args,
            "result": f"Unknown tool: {tool_name}",
            "status": "error",
        }

    def get_available_tools(self) -> List[str]:
        """Get list of available tool names.

        Derived from the one tool catalogue, ``tools.tool_records`` (#22276): registry
        tools (each with its execution location), the spill read tool when its flag is
        on, and the browser tools from BROWSER_TOOL_NAMES (Issue #2609).
        """
        from tools.tool_records import prompt_tool_names  # noqa: PLC0415 - tool_records derives from this class

        return prompt_tool_names()


from autobot_shared.singleton_factory import lazy_singleton  # noqa: E402

get_tool_registry = lazy_singleton(ToolRegistry)
