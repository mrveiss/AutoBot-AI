# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Secure Sandbox API

API endpoints for executing commands in the secure Docker sandbox environment.
"""

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException

from api.sandbox_health import probe_sandbox
from api.schemas_code import (
    SandboxExamplesResponse,
    SandboxExecutionResponse,
    SandboxSecurityLevelsResponse,
    SandboxStatsResponse,
)
from api.schemas_workflows import (
    SandboxBatchRequest,
    SandboxExecuteRequest,
    SandboxScriptRequest,
)
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from constants.network_constants import NetworkConstants
from secure_sandbox_executor import (
    SandboxConfig,
    SandboxExecutionMode,
    SandboxSecurityLevel,
    get_secure_sandbox,
)
from utils.response_builder import (
    error_response,
    service_unavailable_response,
    success_response,
)

router = APIRouter()
logger = get_logger(__name__)


@router.post("/execute", response_model=SandboxExecutionResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="execute_command",
    error_code_prefix="SANDBOX",
)
async def execute_command(
    request: SandboxExecuteRequest,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Execute a command in the secure sandbox.

    Features:
    - Multi-level security isolation (low, medium, high)
    - Resource usage monitoring
    - Command validation
    - Security event logging

    Issue #744: Requires admin authentication.
    """
    try:
        logger.info("Sandbox execution request: %s...", request.command[:50])

        # Validate security level and build config
        security_level = _validate_security_level(request.security_level)
        config = SandboxConfig(
            security_level=security_level,
            execution_mode=SandboxExecutionMode(request.execution_mode),
            **_asked_timeout(request),
            enable_network=request.enable_network,
            environment=request.environment,
        )

        # Get sandbox instance with lazy initialization
        sandbox = _get_sandbox_or_raise("Secure sandbox unavailable - command execution blocked for security")

        # Execute command
        result = await sandbox.execute_command(request.command, config)
        data = _build_execution_result_data(result)

        if result.success:
            return success_response(data=data, message="Command executed successfully")
        return error_response(
            error="Command execution failed",
            status_code=400,
            error_code="EXECUTION_FAILED",
            details=data,
        )

    except Exception as e:
        logger.error("Sandbox execution error: %s", e)
        return error_response(
            error="Sandbox execution failed",
            status_code=500,
            error_code="SANDBOX_ERROR",
        )


@router.post("/execute/script", response_model=SandboxExecutionResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="execute_script",
    error_code_prefix="SANDBOX",
)
async def execute_script(
    request: SandboxScriptRequest,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Execute a script in the secure sandbox.

    Supports multiple languages:
    - bash/sh: Shell scripts
    - python/python3: Python scripts

    Issue #744: Requires admin authentication.
    """
    try:
        logger.info("Sandbox script execution: %s", request.language)

        # Validate security level and build config
        security_level = _validate_security_level(request.security_level)
        config = SandboxConfig(
            security_level=security_level,
            execution_mode=SandboxExecutionMode.SCRIPT,
            **_asked_timeout(request),
            enable_network=request.enable_network,
            environment=request.environment,
        )

        # Get sandbox instance with lazy initialization
        sandbox = _get_sandbox_or_raise("Secure sandbox unavailable - script execution blocked for security")

        # Execute script
        result = await sandbox.execute_script(request.script_content, request.language, config)
        data = _build_execution_result_data(result)

        if result.success:
            return success_response(data=data, message="Script executed successfully")
        return error_response(
            error="Script execution failed",
            status_code=400,
            error_code="SCRIPT_EXECUTION_FAILED",
            details=data,
        )

    except Exception as e:
        logger.error("Script execution error: %s", e)
        return error_response(
            error="Script execution failed",
            status_code=500,
            error_code="SANDBOX_ERROR",
        )


@router.post("/execute/batch", response_model=SandboxExecutionResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="execute_batch",
    error_code_prefix="SANDBOX",
)
async def execute_batch(
    request: SandboxBatchRequest,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Execute multiple commands in sequence within a single sandbox (Issue #665: refactored).

    Features:
    - Sequential command execution
    - Optional stop on error
    - Aggregate results

    Issue #744: Requires admin authentication.
    """
    try:
        logger.info("Batch execution: %s commands", len(request.commands))

        # Validate security level
        security_level = _validate_batch_security_level(request.security_level)

        # Create batch script
        script_content = _build_batch_script(request.commands, request.stop_on_error)

        # Create sandbox configuration
        config = SandboxConfig(
            security_level=security_level,
            execution_mode=SandboxExecutionMode.BATCH,
            timeout=request.timeout,
            enable_network=request.enable_network,
        )

        # Get sandbox instance with lazy initialization
        sandbox = _get_sandbox_or_raise("Secure sandbox unavailable - batch execution blocked for security")

        # Execute as script
        result = await sandbox.execute_script(script_content, "bash", config)

        data = _build_batch_result_data(request.commands, result)
        if result.success:
            return success_response(data=data, message="Batch executed successfully")
        return error_response(
            error="Batch execution failed",
            status_code=400,
            error_code="BATCH_EXECUTION_FAILED",
            details=data,
        )

    except Exception as e:
        logger.error("Batch execution error: %s", e)
        return error_response(
            error="Batch execution failed",
            status_code=500,
            error_code="SANDBOX_ERROR",
        )


def _asked_timeout(request) -> dict:
    """The caller's own timeout; without one the configured sandbox timeout stands (#19342)."""
    return {"timeout": request.timeout} if "timeout" in request.model_fields_set else {}


def _validate_security_level(security_level_str: str) -> SandboxSecurityLevel:
    """Helper for execute_command/execute_script/execute_batch. Ref: #1088."""
    try:
        return SandboxSecurityLevel(security_level_str)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid security level. Must be one of: {[level.value for level in SandboxSecurityLevel]}",
        )


def _get_sandbox_or_raise(detail: str):
    """Helper for execute_command/execute_script/execute_batch. Ref: #1088."""
    sandbox = get_secure_sandbox()
    if sandbox is None:
        raise HTTPException(status_code=503, detail=detail)
    return sandbox


def _build_execution_result_data(result: Any) -> Dict[str, Any]:
    """Helper for execute_command/execute_script. Ref: #1088."""
    return {
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "execution_time": result.execution_time,
        "container_id": result.container_id,
        "security_events": result.security_events,
        "resource_usage": result.resource_usage,
        "metadata": result.metadata,
    }


def _validate_batch_security_level(security_level_str: str) -> SandboxSecurityLevel:
    """Validate and parse security level (Issue #665: extracted helper)."""
    return _validate_security_level(security_level_str)


def _build_batch_script(commands: List[str], stop_on_error: bool) -> str:
    """Build batch script from commands (Issue #665: extracted helper)."""
    script_lines = ["#!/bin/bash", "set -e" if stop_on_error else ""]

    for i, command in enumerate(commands):
        script_lines.append(f"echo '=== Executing command {i+1}/{len(commands)} ==='")
        script_lines.append(command)
        script_lines.append("echo '=== Command completed ==='")
        script_lines.append("")

    return "\n".join(script_lines)


def _build_batch_result_data(commands: List[str], result: Any) -> Dict[str, Any]:
    """Build batch result data (Issue #665: extracted helper)."""
    return {
        "commands_count": len(commands),
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "execution_time": result.execution_time,
        "container_id": result.container_id,
        "security_events": result.security_events,
        "resource_usage": result.resource_usage,
        "metadata": result.metadata,
    }


@router.get("/stats", response_model=SandboxStatsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_sandbox_stats",
    error_code_prefix="SANDBOX",
)
async def get_sandbox_stats(
    current_user: dict = Depends(get_current_user),
):
    """
    Get sandbox execution statistics.

    Returns:
    - Successful/failed execution counts
    - Active container count
    - Available security levels

    Issue #744: Requires authenticated user.
    """
    try:
        # Get sandbox instance with lazy initialization
        sandbox = get_secure_sandbox()
        if sandbox is None:
            return service_unavailable_response(
                service="Secure sandbox",
                retry_after=30,
            )

        stats = await sandbox.get_sandbox_stats()
        health = await probe_sandbox()
        containerised = bool((health.data or {}).get("containerised"))

        return success_response(
            data={
                # #14872: "operational" said nothing about whether a
                # container was involved. A sandbox that is up and not
                # containerised is the state this endpoint used to hide.
                "status": "operational" if containerised else "degraded_uncontainerised",
                "containerised": containerised,
                "statistics": stats,
                "capabilities": {
                    "security_levels": ["low", "medium", "high"],
                    "execution_modes": ["command", "script", "batch", "interactive"],
                    "supported_languages": ["bash", "sh", "python", "python3"],
                    "monitoring_enabled": True,
                    # #14872: this was the literal `True`, reported whether or
                    # not anything was isolating anything. It now comes from the
                    # same measurement the `sandbox` health probe publishes.
                    "network_isolation": containerised,
                    "resource_limits": containerised,
                },
            },
            message="Sandbox stats retrieved",
        )

    except Exception as e:
        logger.error("Stats retrieval error: %s", e)
        return error_response(
            error="Failed to get stats",
            status_code=500,
            error_code="STATS_ERROR",
        )


@router.get("/security-levels", response_model=SandboxSecurityLevelsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_security_levels",
    error_code_prefix="SANDBOX",
)
async def get_security_levels(
    current_user: dict = Depends(get_current_user),
):
    """
    Get detailed information about available security levels.

    Issue #744: Requires authenticated user.
    """
    return success_response(
        data={
            "levels": {
                "high": {
                    "description": "Maximum isolation with strict command whitelist",
                    "features": [
                        "Command whitelist enforcement",
                        "No network access",
                        "Read-only filesystem",
                        "Minimal capabilities",
                        "Resource monitoring",
                        "Security event logging",
                    ],
                    "use_cases": [
                        "Untrusted code execution",
                        "User-submitted scripts",
                        "Security testing",
                    ],
                },
                "medium": {
                    "description": "Balanced security with controlled network access",
                    "features": [
                        "Command validation",
                        "Limited network access",
                        "Restricted filesystem",
                        "Basic capabilities",
                        "Resource limits",
                    ],
                    "use_cases": [
                        "Package installation",
                        "Build processes",
                        "Data processing",
                    ],
                },
                "low": {
                    "description": "Permissive mode for trusted operations",
                    "features": [
                        "Most commands allowed",
                        "Network access permitted",
                        "Filesystem access",
                        "Extended capabilities",
                    ],
                    "use_cases": [
                        "Development tasks",
                        "System maintenance",
                        "Trusted automation",
                    ],
                },
            },
            "default": "high",
        },
        message="Security levels retrieved",
    )


@router.get("/examples", response_model=SandboxExamplesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_sandbox_examples",
    error_code_prefix="SANDBOX",
)
async def get_sandbox_examples(
    current_user: dict = Depends(get_current_user),
):
    """
    Get example sandbox execution requests.

    Issue #744: Requires authenticated user.
    """
    return success_response(
        data={
            "examples": {
                "simple_command": {
                    "description": "Execute a simple command",
                    "request": {
                        "command": "echo 'Hello from secure sandbox!'",
                        "security_level": "high",
                    },
                },
                "python_script": {
                    "description": "Execute a Python script",
                    "request": {
                        "script_content": (
                            "import sys\nlogger.info(f'Python {sys.version}')\n"
                            "logger.info('Secure execution successful!')"
                        ),
                        "language": "python",
                        "security_level": "medium",
                    },
                },
                "batch_commands": {
                    "description": "Execute multiple commands in sequence",
                    "request": {
                        "commands": [
                            "echo 'Starting batch execution'",
                            "ls -la /sandbox",
                            "python3 -c 'print(\"Python is available\")'",  # noqa: print
                            "echo 'Batch completed'",
                        ],
                        "security_level": "high",
                        "stop_on_error": True,
                    },
                },
                "network_enabled": {
                    "description": ("Execute with network access (medium/low security only)"),
                    "request": {
                        "command": f"ping -c 3 {NetworkConstants.PUBLIC_DNS_IP}",
                        "security_level": "medium",
                        "enable_network": True,
                    },
                },
            },
            "usage_tips": [
                "Always use the highest security level that meets your needs",
                "Monitor security events for suspicious activity",
                "Set appropriate timeouts to prevent resource exhaustion",
                "Use batch execution for related commands",
                "Enable network only when absolutely necessary",
            ],
        },
        message="Examples retrieved",
    )
