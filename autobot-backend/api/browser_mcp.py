# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Browser Automation MCP Bridge
Exposes browser automation operations as MCP tools for LLM agents
Integrates with AutoBot's Browser VM (uses ServiceURLs.BROWSER_SERVICE) using Playwright

Provides comprehensive browser automation capabilities:
- Navigation (navigate, go_back, go_forward)
- Interaction (click, fill, select, hover)
- Capture (screenshot, get_text, get_attribute)
- Execution (evaluate JavaScript)
- Waiting (wait_for_selector)

Security Model:
- URL admission by a DNS-resolving public-address guard, with an explicit
  internal-host exception set whose fleet half comes from the SLM node
  registry (services/browser_url_guard.py, services/fleet_registry.py).
  There is no URL allowlist — #13236 step 5 removed the one that existed as
  bypassable, and #15228 stopped the refusal text naming it.
- Script validation and sanitization
- Rate limiting for automation requests
- Comprehensive audit logging
- No persistent browser state between requests

Issue #49 - Additional MCP Bridges (Browser, HTTP, Database, Git)
"""

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from typing import List

import aiohttp
from fastapi import APIRouter, Depends, HTTPException

from api.schemas_code import MCPTool
from api.schemas_system import (
    BrowserClickIndexRequest,
    BrowserClickIndexResponse,
    BrowserClickRequest,
    BrowserClickResponse,
    BrowserEvaluateRequest,
    BrowserEvaluateResponse,
    BrowserFillIndexRequest,
    BrowserFillIndexResponse,
    BrowserFillRequest,
    BrowserFillResponse,
    BrowserGetAttributeRequest,
    BrowserGetAttributeResponse,
    BrowserGetTextRequest,
    BrowserGetTextResponse,
    BrowserHoverIndexRequest,
    BrowserHoverIndexResponse,
    BrowserHoverRequest,
    BrowserHoverResponse,
    BrowserInterceptApiRequest,
    BrowserInterceptApiResponse,
    BrowserMcpStatusResponse,
    BrowserNavigateRequest,
    BrowserNavigateResponse,
    BrowserPageSnapshotRequest,
    BrowserPageSnapshotResponse,
    BrowserScreenshotRequest,
    BrowserScreenshotResponse,
    BrowserSelectIndexRequest,
    BrowserSelectIndexResponse,
    BrowserSelectRequest,
    BrowserSelectResponse,
    BrowserStateRequest,
    BrowserStateResponse,
    BrowserWaitForSelectorRequest,
    BrowserWaitForSelectorResponse,
)
from auth_middleware import check_admin_permission
from autobot_shared.env_registry import env
from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.rate_limiter import RateLimiter
from autobot_shared.time_utils import now_utc
from autobot_shared.url_safety import is_public_url_async
from constants.network_constants import ServiceURLs
from research_browser_manager import get_research_browser_manager
from services import browser_url_guard as _guard
from services.fleet_registry import fleet_snapshot
from services.mcp_bridge_manifest import MCPBridgeManifest
from services.web_pipeline.interceptor import XHRInterceptor
from services.web_pipeline.snapshot import AccessibilitySnapshot
from type_defs.common import Metadata

MANIFEST = MCPBridgeManifest(
    name="browser_mcp",
    version="unknown",  # the repo declares no version; never an invented number (#17821)
    description="Browser Automation - Secure Web Interaction via Playwright",
    features=["navigate", "click", "fill", "screenshot", "evaluate", "wait", "scraping"],
    endpoint="/api/browser/mcp/tools",
)

logger = get_logger(__name__)
_BROWSER_VM_REQUEST_TIMEOUT_S = env_float_clamped("AUTOBOT_BROWSER_VM_REQUEST_TIMEOUT_S", 60.0, positive_finite=True)
_BROWSER_VM_HEALTH_TIMEOUT_S = env_float_clamped("AUTOBOT_BROWSER_VM_HEALTH_TIMEOUT_S", 5.0, positive_finite=True)
router = APIRouter(
    tags=["browser_mcp", "mcp"],
    dependencies=[Depends(check_admin_permission)],
)

# URL admission lives in services/browser_url_guard.py (#15228); re-exported: chat_workflow/browser_tool_handler.py
# imports these lazily and several tests patch them at api.browser_mcp.<name>.
#: Complete vocabulary of ``browser_vm.status`` on GET /mcp/status; the SLM frontend maps exactly this set
#: (autobot-slm-frontend/src/utils/browserVmStatus.ts) and test_browser_status_contract.py pins both (#15228).
BROWSER_VM_HEALTHY = "healthy"
BROWSER_VM_DEGRADED = "degraded"
BROWSER_VM_UNAVAILABLE = "unavailable"
BROWSER_VM_STATUS_VALUES = (BROWSER_VM_HEALTHY, BROWSER_VM_DEGRADED, BROWSER_VM_UNAVAILABLE)

ALLOWED_URL_SCHEMES = _guard.ALLOWED_URL_SCHEMES
INTERNAL_HOST_EXCEPTIONS = _guard.INTERNAL_HOST_EXCEPTIONS
is_url_allowed = _guard.is_url_allowed
classify_url = _guard.classify_url
BROWSER_VM_URL = ServiceURLs.BROWSER_SERVICE

# #11539: the browser-worker keys one isolated BrowserContext per session_id (cookies/localStorage/auth never
# cross conversations). A call without an explicit session_id maps to this bucket (prior single-session behavior).
DEFAULT_BROWSER_SESSION_ID = "default"

# Rate limiting: max requests per minute
MAX_REQUESTS_PER_MINUTE = env_int_clamped("AUTOBOT_MCP_BROWSER_RATE_LIMIT", 60, min_v=1, max_v=1_000_000)
RATE_LIMIT_WINDOW_SECONDS = env("AUTOBOT_MCP_BROWSER_RATE_WINDOW_S")  # registered range: out of range -> 60
# One global Redis-backed count shared by every worker (#18087); fails open when Redis is down.
_rate_limiter = RateLimiter("mcp:browser", log_label="mcp:browser")
_RATE_LIMIT_KEY = "global"


def _worker_payload(result: dict) -> dict:  # worker nests its payload under "result"; non-dict = none (#22142)
    return r if isinstance(r := result.get("result"), dict) else {}


# Blocked JavaScript patterns (security) - enhanced to prevent bypass vectors
BLOCKED_JS_PATTERNS = [
    r"eval\s*\(",
    r"Function\s*\(",
    r"document\.cookie",
    r"localStorage",
    r"sessionStorage",
    r"XMLHttpRequest",
    r"fetch\s*\(",
    r"window\.open",
    # Enhanced patterns to prevent bypass vectors
    r'\["eval"\]',  # Bracket notation: window["eval"]()
    r"\['eval'\]",  # Single quote bracket notation
    r"globalThis\.",  # Alternative global access
    r"document\.write",  # XSS vector
    r"\.innerHTML\s*=",  # DOM manipulation
    r"window\.location\s*=",  # Navigation hijacking
    r"window\[['\"]",  # Generic bracket access to window
    r"this\[['\"]eval",  # this["eval"] bypass
]


def is_script_safe(script: str) -> bool:
    """
    Validate JavaScript code for potentially dangerous patterns

    Security measures:
    - Block eval() and Function() constructors
    - Block cookie/storage access
    - Block network requests from scripts
    - Block window manipulation
    """
    try:
        for pattern in BLOCKED_JS_PATTERNS:
            if re.search(pattern, script, re.IGNORECASE):
                logger.warning("Blocked dangerous JavaScript pattern: %s", pattern)
                return False
        return True
    except Exception as e:
        logger.error("Script validation error: %s", e)
        return False


def _get_browser_navigation_tools() -> List[MCPTool]:
    """
    Get MCP tools for browser navigation operations.

    Issue #281: Extracted from get_browser_mcp_tools to reduce function length
    and improve maintainability of tool definitions by category.

    Returns:
        List of navigation-related browser MCP tools
    """
    return [
        MCPTool(
            name="navigate",
            description="Navigate browser to specified URL with configurable wait conditions",
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL to navigate to"},
                    "wait_until": {
                        "type": "string",
                        "enum": ["load", "domcontentloaded", "networkidle"],
                        "description": "Wait condition",
                        "default": "load",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Timeout in milliseconds",
                        "default": 30000,
                    },
                },
                "required": ["url"],
            },
        ),
        MCPTool(
            name="wait_for_selector",
            description="Wait for element to appear or reach specified state",
            input_schema={
                "type": "object",
                "properties": {
                    "selector": {
                        "type": "string",
                        "description": "CSS selector to wait for",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Timeout in milliseconds",
                        "default": 30000,
                    },
                    "state": {
                        "type": "string",
                        "enum": ["attached", "detached", "visible", "hidden"],
                        "description": "Element state to wait for",
                        "default": "visible",
                    },
                },
                "required": ["selector"],
            },
        ),
    ]


def _create_click_tool() -> MCPTool:
    """
    Create MCP tool definition for clicking elements.

    Issue #620.
    """
    return MCPTool(
        name="click",
        description="Click on an element identified by CSS selector",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for element",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in milliseconds",
                    "default": 5000,
                },
            },
            "required": ["selector"],
        },
    )


def _create_fill_tool() -> MCPTool:
    """
    Create MCP tool definition for filling input fields.

    Issue #620.
    """
    return MCPTool(
        name="fill",
        description="Fill input field with specified value",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for input field",
                },
                "value": {"type": "string", "description": "Value to fill"},
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in milliseconds",
                    "default": 5000,
                },
            },
            "required": ["selector", "value"],
        },
    )


def _create_select_tool() -> MCPTool:
    """
    Create MCP tool definition for selecting dropdown options.

    Issue #620.
    """
    return MCPTool(
        name="select",
        description="Select option from dropdown/select element",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for select element",
                },
                "value": {"type": "string", "description": "Value to select"},
            },
            "required": ["selector", "value"],
        },
    )


def _create_hover_tool() -> MCPTool:
    """
    Create MCP tool definition for hovering over elements.

    Issue #620.
    """
    return MCPTool(
        name="hover",
        description="Hover mouse over element",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for element",
                }
            },
            "required": ["selector"],
        },
    )


def _get_browser_interaction_tools() -> List[MCPTool]:
    """
    Get MCP tools for browser interaction operations (click, fill, select, hover).

    Issue #281: Extracted from get_browser_mcp_tools to reduce function length.
    Issue #620: Further refactored to use individual tool creation helpers.

    Returns:
        List of interaction-related browser MCP tools
    """
    return [
        _create_click_tool(),
        _create_fill_tool(),
        _create_select_tool(),
        _create_hover_tool(),
    ]


def _get_indexed_interaction_tools() -> List[MCPTool]:
    """MCP tools for indexed interactive-element actions (#11537).

    OpenManus numbers every interactive element on the page so the model
    clicks/fills by index instead of inventing a CSS selector; the index is
    resolved to a concrete element server-side in the browser worker.
    """
    index_field = {"type": "integer", "description": "Element index from the numbered element menu."}
    # Stale-index guard (#11538 review MINOR 3): echo browser_state's element_count
    # back so the worker rejects the call if the page changed shape since then.
    expected_count_field = {
        "type": "integer",
        "description": "Optional: element_count from the browser_state call this index was chosen against.",
    }
    return [
        MCPTool(
            name="browser_state",
            description=(
                "Get the current page state: URL, title, scroll info, and a numbered " "menu of interactive elements."
            ),
            input_schema={"type": "object", "properties": {}},
        ),
        MCPTool(
            name="click_index",
            description="Click an interactive element by its numbered index from the page's element menu",
            input_schema={
                "type": "object",
                "properties": {
                    "index": index_field,
                    "timeout": {"type": "integer", "description": "Timeout in milliseconds", "default": 10000},
                    "expected_element_count": expected_count_field,
                },
                "required": ["index"],
            },
        ),
        MCPTool(
            name="fill_index",
            description="Fill an interactive element by its numbered index from the page's element menu",
            input_schema={
                "type": "object",
                "properties": {
                    "index": index_field,
                    "value": {"type": "string", "description": "Value to fill into the element"},
                    "timeout": {"type": "integer", "description": "Timeout in milliseconds", "default": 10000},
                    "expected_element_count": expected_count_field,
                },
                "required": ["index", "value"],
            },
        ),
        MCPTool(
            name="select_index",
            description="Select a dropdown option on an element identified by its numbered index",
            input_schema={
                "type": "object",
                "properties": {
                    "index": index_field,
                    "value": {"type": "string", "description": "Value to select"},
                    "expected_element_count": expected_count_field,
                },
                "required": ["index", "value"],
            },
        ),
        MCPTool(
            name="hover_index",
            description="Hover over an interactive element by its numbered index",
            input_schema={
                "type": "object",
                "properties": {"index": index_field, "expected_element_count": expected_count_field},
                "required": ["index"],
            },
        ),
    ]


def _create_screenshot_tool() -> MCPTool:
    """Helper for _get_browser_extraction_tools. Build screenshot MCPTool. Ref: #1088."""
    return MCPTool(
        name="screenshot",
        description="Capture screenshot of page or specific element",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for element (full page if omitted)",
                },
                "full_page": {
                    "type": "boolean",
                    "description": "Capture full scrollable page",
                    "default": False,
                },
            },
        },
    )


def _create_evaluate_tool() -> MCPTool:
    """Helper for _get_browser_extraction_tools. Build evaluate MCPTool. Ref: #1088."""
    return MCPTool(
        name="evaluate",
        description="Execute JavaScript code in browser context (with security restrictions)",
        input_schema={
            "type": "object",
            "properties": {
                "script": {
                    "type": "string",
                    "description": "JavaScript code to execute",
                }
            },
            "required": ["script"],
        },
    )


def _create_get_text_tool() -> MCPTool:
    """Helper for _get_browser_extraction_tools. Build get_text MCPTool. Ref: #1088."""
    return MCPTool(
        name="get_text",
        description="Extract text content from element",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for element",
                }
            },
            "required": ["selector"],
        },
    )


def _create_get_attribute_tool() -> MCPTool:
    """Helper for _get_browser_extraction_tools. Build get_attribute MCPTool. Ref: #1088."""
    return MCPTool(
        name="get_attribute",
        description="Get attribute value from element",
        input_schema={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for element",
                },
                "attribute": {"type": "string", "description": "Attribute name"},
            },
            "required": ["selector", "attribute"],
        },
    )


def _get_browser_extraction_tools() -> List[MCPTool]:
    """Get MCP tools for browser extraction operations. Ref: #1088.

    Issue #281: Extracted from get_browser_mcp_tools to reduce function length.
    """
    return [
        _create_screenshot_tool(),
        _create_evaluate_tool(),
        _create_get_text_tool(),
        _create_get_attribute_tool(),
    ]


def _get_web_pipeline_tools() -> List[MCPTool]:
    """MCP tools that expose web-pipeline services (#5136 Phase 1, closes #5138)."""
    return [
        MCPTool(
            name="page_snapshot",
            description=(
                "Capture the ARIA accessibility tree of a research browser session. "
                "Returns an indented plain-text representation suitable for LLM consumption. "
                "Requires an active session_id from the research browser manager."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "Research browser session ID",
                    }
                },
                "required": ["session_id"],
            },
        ),
        MCPTool(
            name="intercept_api",
            description=(
                "Collect XHR / fetch() requests captured since the last page navigation "
                "in a research browser session. The interception script is injected "
                "automatically on the first call per session. Returns a list of "
                "{url, method, response_status, response_body} dicts."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "Research browser session ID",
                    }
                },
                "required": ["session_id"],
            },
        ),
    ]


@router.get("/mcp/tools", response_model=List[MCPTool])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_browser_mcp_tools",
    error_code_prefix="BROWSER_MCP",
)
async def get_browser_mcp_tools() -> List[MCPTool]:
    """Get available MCP tools for browser automation operations"""
    # Issue #281: Use extracted helpers for tool definitions by category
    tools = []
    tools.extend(_get_browser_navigation_tools())
    tools.extend(_get_browser_interaction_tools())
    tools.extend(_get_indexed_interaction_tools())  # #11537
    tools.extend(_get_browser_extraction_tools())
    tools.extend(_get_web_pipeline_tools())  # #5136 Phase 1
    return tools


# Tool Implementations


async def _reject_non_public_url(params: Metadata) -> None:
    """Validate a ``url`` in *params* with the DNS-resolving guard (#13204).

    No-op when the action carries no URL. Raises 403 rather than returning a
    falsy result so a caller cannot mistake a blocked navigation for an empty
    page.
    """
    url = params.get("url") if isinstance(params, dict) else None
    if not url:
        return

    if not await is_public_url_async(str(url)):
        logger.warning("Blocked browser navigation to non-public URL: %s", url)
        raise HTTPException(
            status_code=403,
            detail="URL is not a public address",
        )


async def send_to_browser_vm(
    action: str,
    params: Metadata,
    session_id: str = DEFAULT_BROWSER_SESSION_ID,
    *,
    internal_ok: bool = False,
) -> Metadata:
    """
    Send automation command to Browser VM

    This is the core communication layer with the Playwright server
    running on the Browser VM (ServiceURLs.BROWSER_SERVICE)

    Issue #11539: ``session_id`` is threaded on every call so the worker
    routes to the BrowserContext dedicated to that conversation instead of a
    single context shared (and its cookies leaked) across every caller.

    #13204: any URL in *params* is validated here, at the transport itself.
    This helper previously performed **no** validation, and it is reachable
    from the agent tool path — ``chat_workflow/tool_handler.py`` forwards a
    model-chosen ``tool_name`` with model-supplied ``params``, so a navigate
    URL could come straight from the model to the browser worker.

    The guard lives here rather than at each call site deliberately: it is the
    one place every current *and future* caller passes through, so a new call
    site cannot reintroduce the gap. An audit found only ``navigate`` carries
    a URL at all — the rest pass selectors, scripts and indices — so this
    validates the URL when present and leaves the others untouched.

    Args:
        internal_ok: Skip the public-address check. Set **only** by this
            module's own ``/browser/mcp/*`` endpoints, which are an admin
            browser-remote-control surface (router-level
            ``check_admin_permission`` plus per-endpoint rate limiting).

            That surface is deliberately allowed to reach internal hosts, and
            the reason is worth recording so this exemption is not later
            removed as a leftover: pointing the browser at an internal service
            and reading what the page actually requests is how wrong API calls
            get found and callers mapped to the right routes. Blocking
            loopback and the VM range would remove that, which is what
            ``ALLOWED_URL_PATTERNS``' loopback and VM-range entries exist for.

            Callers carrying untrusted input — above all the agent tool path,
            where ``tool_handler`` forwards a model-chosen tool name with
            model-supplied params — must leave this False.
    """
    if not internal_ok:
        await _reject_non_public_url(params)

    try:
        http_client = get_http_client()
        payload = {"action": action, "params": params, "session_id": session_id or DEFAULT_BROWSER_SESSION_ID}
        async with await http_client.post(
            f"{BROWSER_VM_URL}/automation",
            json=payload,
            timeout=aiohttp.ClientTimeout(total=_BROWSER_VM_REQUEST_TIMEOUT_S),
        ) as response:
            if response.status != 200:
                error_text = await response.text()
                raise HTTPException(
                    status_code=502,
                    detail=f"Browser VM error: {response.status} - {error_text}",
                )
            try:
                return await response.json()
            except json.JSONDecodeError as e:
                logger.error("Invalid JSON response from Browser VM: %s", e)
                raise HTTPException(
                    status_code=502,
                    detail="Invalid JSON response from Browser VM",
                )
    except asyncio.TimeoutError:
        logger.error("Browser VM request timed out after %.0f seconds", _BROWSER_VM_REQUEST_TIMEOUT_S)
        raise HTTPException(
            status_code=504,
            detail="Browser VM request timed out",
        )
    except aiohttp.ClientError as e:
        logger.error("Browser VM connection error: %s", e)
        raise HTTPException(
            status_code=503,
            detail="Browser VM unavailable",
        )


@router.post("/mcp/navigate", response_model=BrowserNavigateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="navigate_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def navigate_mcp(request: BrowserNavigateRequest) -> Metadata:
    """Navigate browser to URL with security validation"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    # #15228: one refusal sentence used to answer for a non-HTTP scheme, a
    # private-resolving address and a DNS failure alike, and it named a
    # mechanism #13236 step 5 had already deleted. Each cause says its own now.
    decision = await classify_url(request.url)
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.message)

    logger.info("Browser navigation to: %s", request.url)

    result = await send_to_browser_vm(
        "navigate",
        {
            "url": request.url,
            "wait_until": request.wait_until,
            "timeout": request.timeout,
        },
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "navigate",
        "url": request.url,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/click", response_model=BrowserClickResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="click_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def click_mcp(request: BrowserClickRequest) -> Metadata:
    """Click on element by selector"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser click on: %s", request.selector)

    result = await send_to_browser_vm(
        "click",
        {"selector": request.selector, "timeout": request.timeout},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "click",
        "selector": request.selector,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/fill", response_model=BrowserFillResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="fill_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def fill_mcp(request: BrowserFillRequest) -> Metadata:
    """Fill form field with value"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser fill: %s", request.selector)

    result = await send_to_browser_vm(
        "fill",
        {
            "selector": request.selector,
            "value": request.value,
            "timeout": request.timeout,
        },
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "fill",
        "selector": request.selector,
        "value_length": len(request.value),
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/screenshot", response_model=BrowserScreenshotResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="screenshot_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def screenshot_mcp(request: BrowserScreenshotRequest) -> Metadata:
    """Capture screenshot of page or element"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info(f"Browser screenshot: selector={request.selector}, full_page={request.full_page}")

    result = await send_to_browser_vm(
        "screenshot",
        {"selector": request.selector, "full_page": request.full_page},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "screenshot",
        "selector": request.selector,
        "full_page": request.full_page,
        "base64_image": _worker_payload(result).get("image"),
        "mime_type": "image/png",
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/evaluate", response_model=BrowserEvaluateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="evaluate_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def evaluate_mcp(request: BrowserEvaluateRequest) -> Metadata:
    """Execute JavaScript with security validation"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    if not is_script_safe(request.script):
        raise HTTPException(
            status_code=403,
            detail="JavaScript contains blocked patterns (security restriction)",
        )

    logger.info("Browser evaluate: %s...", request.script[:100])

    result = await send_to_browser_vm(
        "evaluate",
        {"script": request.script},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "evaluate",
        "script_preview": request.script[:100],
        "result": result.get("result"),
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/wait_for_selector", response_model=BrowserWaitForSelectorResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="wait_for_selector_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def wait_for_selector_mcp(request: BrowserWaitForSelectorRequest) -> Metadata:
    """Wait for element to reach specified state"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser wait_for_selector: %s (%s)", request.selector, request.state)

    result = await send_to_browser_vm(
        "wait_for_selector",
        {
            "selector": request.selector,
            "timeout": request.timeout,
            "state": request.state,
        },
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "wait_for_selector",
        "selector": request.selector,
        "state": request.state,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/get_text", response_model=BrowserGetTextResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_text_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def get_text_mcp(request: BrowserGetTextRequest) -> Metadata:
    """Extract text content from element"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser get_text: %s", request.selector)

    result = await send_to_browser_vm(
        "get_text",
        {"selector": request.selector},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "get_text",
        "selector": request.selector,
        "text": _worker_payload(result).get("text"),
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/get_attribute", response_model=BrowserGetAttributeResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_attribute_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def get_attribute_mcp(request: BrowserGetAttributeRequest) -> Metadata:
    """Get attribute value from element"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser get_attribute: %s -> %s", request.selector, request.attribute)

    result = await send_to_browser_vm(
        "get_attribute",
        {"selector": request.selector, "attribute": request.attribute},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "get_attribute",
        "selector": request.selector,
        "attribute": request.attribute,
        "value": _worker_payload(result).get("value"),
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/select", response_model=BrowserSelectResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="select_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def select_mcp(request: BrowserSelectRequest) -> Metadata:
    """Select option from dropdown"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser select: %s -> %s", request.selector, request.value)

    result = await send_to_browser_vm(
        "select",
        {"selector": request.selector, "value": request.value},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "select",
        "selector": request.selector,
        "value": request.value,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/hover", response_model=BrowserHoverResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="hover_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def hover_mcp(request: BrowserHoverRequest) -> Metadata:
    """Hover mouse over element"""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser hover: %s", request.selector)

    result = await send_to_browser_vm(
        "hover",
        {"selector": request.selector},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "hover",
        "selector": request.selector,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


# --- Indexed interactive-element endpoints (#11537) ---


@router.post("/mcp/state", response_model=BrowserStateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="browser_state_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def browser_state_mcp(request: BrowserStateRequest) -> Metadata:
    """Get the current page state: URL, title, scroll info, numbered elements."""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    result = await send_to_browser_vm(
        "browser_state",
        {},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "browser_state",
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/click_index", response_model=BrowserClickIndexResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="click_index_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def click_index_mcp(request: BrowserClickIndexRequest) -> Metadata:
    """Click an element by its numbered index, resolved server-side."""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser click_index: %s", request.index)

    result = await send_to_browser_vm(
        "click_index",
        {
            "index": request.index,
            "timeout": request.timeout,
            "expected_element_count": request.expected_element_count,
        },
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "click_index",
        "index": request.index,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/fill_index", response_model=BrowserFillIndexResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="fill_index_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def fill_index_mcp(request: BrowserFillIndexRequest) -> Metadata:
    """Fill an element by its numbered index, resolved server-side."""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser fill_index: %s", request.index)

    result = await send_to_browser_vm(
        "fill_index",
        {
            "index": request.index,
            "value": request.value,
            "timeout": request.timeout,
            "expected_element_count": request.expected_element_count,
        },
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "fill_index",
        "index": request.index,
        "value_length": len(request.value),
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/select_index", response_model=BrowserSelectIndexResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="select_index_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def select_index_mcp(request: BrowserSelectIndexRequest) -> Metadata:
    """Select a dropdown option on an element by its numbered index."""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser select_index: %s -> %s", request.index, request.value)

    result = await send_to_browser_vm(
        "select_index",
        {
            "index": request.index,
            "value": request.value,
            "expected_element_count": request.expected_element_count,
        },
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "select_index",
        "index": request.index,
        "value": request.value,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/hover_index", response_model=BrowserHoverIndexResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="hover_index_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def hover_index_mcp(request: BrowserHoverIndexRequest) -> Metadata:
    """Hover over an element by its numbered index, resolved server-side."""
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    logger.info("Browser hover_index: %s", request.index)

    result = await send_to_browser_vm(
        "hover_index",
        {"index": request.index, "expected_element_count": request.expected_element_count},
        session_id=request.session_id or DEFAULT_BROWSER_SESSION_ID,
        internal_ok=True,
    )

    return {
        "success": True,
        "action": "hover_index",
        "index": request.index,
        "result": result,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


# --- End indexed interactive-element endpoints (#11537) ---


@router.get("/mcp/status", response_model=BrowserMcpStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_browser_mcp_status",
    error_code_prefix="BROWSER_MCP",
)
async def get_browser_mcp_status() -> Metadata:
    """Get Browser MCP bridge status and statistics"""
    # Check Browser VM connectivity
    vm_status = BROWSER_VM_UNAVAILABLE
    try:
        http_client = get_http_client()
        async with await http_client.get(
            f"{BROWSER_VM_URL}/health",
            timeout=aiohttp.ClientTimeout(total=_BROWSER_VM_HEALTH_TIMEOUT_S),
        ) as response:
            if response.status == 200:
                vm_status = BROWSER_VM_HEALTHY
            else:
                vm_status = BROWSER_VM_DEGRADED
    except Exception:
        vm_status = BROWSER_VM_UNAVAILABLE

    fleet = await fleet_snapshot()

    # Global (cross-worker) count; a sliding window has no single reset instant,
    # so reset_time is the latest moment the current count can still be in force.
    remaining = await _rate_limiter.get_remaining_in_window(
        _RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS
    )
    current_count = MAX_REQUESTS_PER_MINUTE - remaining
    window_end = now_utc() + timedelta(seconds=RATE_LIMIT_WINDOW_SECONDS if current_count else 0)
    reset_time_iso = window_end.isoformat()

    return {
        "success": True,
        "bridge": "browser_mcp",
        "browser_vm": {
            "url": BROWSER_VM_URL,
            "status": vm_status,
        },
        "security": {
            # #13236 step 5: URLs are validated by the DNS-resolving guard,
            # not a pattern list. What remains configurable is the set of
            # internal hosts this admin surface may still reach.
            "url_validation": "dns_resolving_public_address_guard",
            "internal_host_exceptions": len(INTERNAL_HOST_EXCEPTIONS) + len(fleet.hosts),
            # #15227/#15228: membership is the SLM node registry's answer. A
            # registry that could not be read degrades to the configured core
            # hosts and says so here, so no surface shows a stale set as live.
            "fleet_membership_source": fleet.source,
            "fleet_nodes": fleet.node_count,
            "blocked_js_patterns": len(BLOCKED_JS_PATTERNS),
            "rate_limit": f"{MAX_REQUESTS_PER_MINUTE} requests/minute",
        },
        "rate_limit_status": {
            "current_count": current_count,
            "max_per_minute": MAX_REQUESTS_PER_MINUTE,
            "reset_time": reset_time_iso,
        },
        "tools_available": len(await get_browser_mcp_tools()),  # the list /mcp/tools serves (#16615)
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/page_snapshot", response_model=BrowserPageSnapshotResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="page_snapshot_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def page_snapshot_mcp(request: BrowserPageSnapshotRequest) -> Metadata:
    """Return the ARIA accessibility tree for a research browser session as plain text.

    Wires in AccessibilitySnapshot from services/web_pipeline/snapshot.py (#5136 Phase 1,
    closes #5138).
    """
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    manager = get_research_browser_manager()
    session = manager.get_session(request.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.page is None:
        raise HTTPException(status_code=400, detail="Browser page not initialized")

    logger.info("page_snapshot_mcp: session=%s", request.session_id)

    snap = AccessibilitySnapshot()
    tree = await snap.capture(session.page)
    accessibility_text = snap.to_text(tree) if tree is not None else ""

    return {
        "success": True,
        "action": "page_snapshot",
        "session_id": request.session_id,
        "accessibility_text": accessibility_text,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.post("/mcp/intercept_api", response_model=BrowserInterceptApiResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="intercept_api_mcp",
    error_code_prefix="BROWSER_MCP",
)
async def intercept_api_mcp(request: BrowserInterceptApiRequest) -> Metadata:
    """Collect XHR/fetch requests captured in a research browser session.

    Wires in XHRInterceptor from services/web_pipeline/interceptor.py (#5136 Phase 1,
    closes #5138).  Injects the interception script if not already present, then
    collects whatever the page has captured so far.
    """
    if not await _rate_limiter.acquire_window(_RATE_LIMIT_KEY, MAX_REQUESTS_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    manager = get_research_browser_manager()
    session = manager.get_session(request.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.page is None:
        raise HTTPException(status_code=400, detail="Browser page not initialized")

    logger.info("intercept_api_mcp: session=%s", request.session_id)

    interceptor = XHRInterceptor()
    # Inject the shim (idempotent — safe to call if already injected)
    await session.page.add_init_script(interceptor.generate_intercept_script())
    captured = await interceptor.collect_results(session.page)

    return {
        "success": True,
        "action": "intercept_api",
        "session_id": request.session_id,
        "requests": [r.to_dict() for r in captured],
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }
