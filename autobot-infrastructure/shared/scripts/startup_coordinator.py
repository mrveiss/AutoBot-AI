#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Startup Coordinator

Manages startup sequence with proper state reporting and dependencies.
Each component reports its state before dependent components can start.
"""

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set

import aiohttp
import psutil

# Runs from any directory with no PYTHONPATH: put the repository root on the path for
# `autobot_shared` (#18289).
import repo_root_bootstrap  # noqa: E402,F401 - puts the repo root on sys.path (#22566)
from startup_state import (  # noqa: E402
    adopt_ready_dependencies,
    blocked_by_earlier_run,
    forget_state_if_idle,
    stop_recorded,
    write_state,
)

from autobot_shared.generated_file_output import exclusive_file_lock  # noqa: E402
from autobot_shared.log_dir import FirstWriteFileHandler, resolve_logs_dir  # noqa: E402
from autobot_shared.network_constants import NetworkConstants, ServiceURLs  # noqa: E402
from autobot_shared.process_group import ProcessGroupSurvivedError, process_start_id, stop_process_group  # noqa: E402
from autobot_shared.redis_client import get_async_redis_client  # noqa: E402
from autobot_shared.redis_management.endpoint import resolve_redis_endpoint  # noqa: E402
from autobot_shared.ssot_constants import TimingConstants  # noqa: E402

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        FirstWriteFileHandler(str(resolve_logs_dir() / "startup_coordinator.log")),
    ],
)
logger = logging.getLogger(__name__)


class ComponentState(Enum):
    """States a component can be in during startup"""

    PENDING = "pending"
    STARTING = "starting"
    READY = "ready"
    FAILED = "failed"
    STOPPED = "stopped"


def _restore_component_from_data(comp: "ComponentInfo", data: dict) -> None:
    """Restore component state from saved data (Issue #315 - extracted)."""
    comp.state = ComponentState(data.get("state", "pending"))
    comp.pid = data.get("pid")
    comp.health_status = HealthStatus(data.get("health_status", "unknown"))


async def _check_redis_health() -> bool:
    """Check Redis health via centralized client (Issue #315 - extracted)."""
    try:
        redis_client = await get_async_redis_client(database="main")
        if redis_client:
            await redis_client.ping()
            return True
        return False
    except Exception:
        return False


def _terminate_process_gracefully(name: str, process: subprocess.Popen) -> bool:
    """Stop a component's whole process group (#19496); False if it was already gone."""
    logger.info("Stopping %s (PID: %s)", name, process.pid)
    if not stop_process_group(process):
        return False
    logger.info("✅ %s stopped", name)
    return True


class HealthStatus(Enum):
    """Health check results"""

    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


@dataclass
class ComponentInfo:
    """Information about a startup component"""

    name: str
    state: ComponentState = ComponentState.PENDING
    pid: Optional[int] = None
    pid_started: Optional[str] = None  # process_start_id of the leader: tells it from a later reuse of the pid
    port: Optional[int] = None
    health_url: Optional[str] = None
    dependencies: List[str] = None
    start_command: Optional[List[str]] = None  # argv, never a shell string (#19496)
    health_status: HealthStatus = HealthStatus.UNKNOWN
    start_time: Optional[float] = None
    ready_time: Optional[float] = None
    error_message: Optional[str] = None

    def __post_init__(self):
        """Initialize default dependencies list if not provided."""
        if self.dependencies is None:
            self.dependencies = []


class StartupCoordinator:
    """Coordinates the startup of AutoBot components with proper dependency management"""

    def __init__(self):
        """Initialize startup coordinator with component definitions and state management."""
        self.components: Dict[str, ComponentInfo] = {}
        self.processes: Dict[str, subprocess.Popen] = {}
        self.startup_state_file = Path("data/startup_state.json")
        self.max_startup_time = 300  # 5 minutes max for any component
        self.health_check_timeout = 5  # 5 seconds for health checks

        # Define component startup order and dependencies
        self._define_components()

    def _define_components(self):
        """Define all components and their dependencies"""

        # Core infrastructure (no dependencies)
        self.components["redis"] = ComponentInfo(
            name="redis",
            # #19232: the endpoint the canonical client dials, not a loopback literal
            port=resolve_redis_endpoint().port,
            health_url=resolve_redis_endpoint().url(with_auth=False),
            dependencies=[],
        )

        self.components["logging"] = ComponentInfo(name="logging", dependencies=[])

        # Configuration (no dependencies - just loads config files)
        self.components["config"] = ComponentInfo(name="config", dependencies=[])

        # Backend API (depends on redis and config)
        self.components["backend"] = ComponentInfo(
            name="backend",
            port=NetworkConstants.BACKEND_PORT,
            health_url=f"{ServiceURLs.BACKEND_LOCAL}/api/system/health",
            dependencies=["redis", "config"],
            start_command=[
                "uvicorn", "main:app", "--host", NetworkConstants.BIND_ALL_INTERFACES, "--port", str(NetworkConstants.BACKEND_PORT),
                "--log-level", "info",
            ],  # fmt: skip
        )

        # Frontend (depends on backend being ready)
        self.components["frontend"] = ComponentInfo(
            name="frontend",
            port=NetworkConstants.FRONTEND_PORT,
            health_url=ServiceURLs.FRONTEND_LOCAL,
            dependencies=["backend"],
            start_command=["npm", "run", "dev"],
        )

        # Optional components
        self.components["ai_stack"] = ComponentInfo(name="ai_stack", dependencies=["redis", "config"])

    def save_state(self) -> bool:
        """Save current startup state to file; False when it could not be saved."""
        try:
            write_state(self.startup_state_file, self.components)
        except Exception as e:
            logger.error("Failed to save startup state: %s", e)
            return False
        return True

    def load_state(self):
        """Load startup state from file if it exists (Issue #315 - refactored)."""
        if not self.startup_state_file.exists():
            return

        try:
            with open(self.startup_state_file, "r", encoding="utf-8") as f:
                state_data = json.load(f)

            for name, data in state_data.items():
                if name in self.components:
                    _restore_component_from_data(self.components[name], data)

            logger.info("Loaded previous startup state")
        except Exception as e:
            logger.warning("Could not load previous startup state: %s", e)

    async def check_health(self, component: ComponentInfo) -> bool:
        """Check if a component is healthy (Issue #315 - refactored)."""
        if not component.health_url:
            return component.pid and psutil.pid_exists(component.pid)

        try:
            healthy = await self._perform_health_check(component)
            component.health_status = HealthStatus.HEALTHY if healthy else HealthStatus.UNHEALTHY
            return healthy
        except Exception as e:
            logger.debug("Health check failed for %s: %s", component.name, e)
            component.health_status = HealthStatus.UNHEALTHY
            return False

    async def _perform_health_check(self, component: "ComponentInfo") -> bool:
        """Perform the actual health check based on URL type (Issue #315 - extracted, #359 - async)."""
        if component.health_url.startswith("http"):
            # Issue #359: Use async HTTP client instead of blocking requests
            timeout = aiohttp.ClientTimeout(total=self.health_check_timeout)
            # raw-session: health probe: a new connection each time shows the process now running accepts one
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(component.health_url) as response:
                    return response.status == 200

        if component.health_url.startswith("redis"):
            # Issue #359: Direct async call instead of creating new event loop
            return await _check_redis_health()

        return False

    def check_dependencies_ready(self, component: ComponentInfo) -> bool:
        """Check if all dependencies of a component are ready"""
        for dep_name in component.dependencies:
            if dep_name not in self.components:
                logger.error(
                    "Unknown dependency '%s' for component '%s'",
                    dep_name,
                    component.name,
                )
                return False

            dep = self.components[dep_name]
            if dep.state != ComponentState.READY:
                logger.debug(
                    "Dependency '%s' not ready for '%s' (state: %s)",
                    dep_name,
                    component.name,
                    dep.state,
                )
                return False

        return True

    def _get_component_env_and_cwd(self, component: ComponentInfo) -> tuple:
        """Get environment and working directory for a component (Issue #665: extracted helper)."""
        env = os.environ.copy()
        cwd = None

        if component.name == "backend":
            cwd = "backend"
            env["PYTHONPATH"] = os.path.abspath(".") + ":" + env.get("PYTHONPATH", "")
        elif component.name == "frontend":
            cwd = "autobot-vue"

        return env, cwd

    async def _wait_for_component_health(self, component: ComponentInfo, process: subprocess.Popen) -> bool:
        """Wait for component to become healthy with timeout (Issue #665: extracted helper)."""
        max_wait = self.max_startup_time
        check_interval = 2

        for attempt in range(0, max_wait, check_interval):
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                error_msg = f"Process died: {stderr.decode()}"
                logger.error("❌ %s failed: %s", component.name, error_msg)
                component.error_message = error_msg
                component.state = ComponentState.FAILED
                self.save_state()
                return False

            if await self.check_health(component):
                component.state = ComponentState.READY
                component.ready_time = time.time()
                startup_duration = component.ready_time - component.start_time
                logger.info("✅ %s is ready (took %.1fs)", component.name, startup_duration)
                self.save_state()
                return True

            if attempt % 10 == 0 and attempt > 0:
                logger.info(
                    "⏳ Waiting for %s to be ready... (%ss elapsed)",
                    component.name,
                    attempt,
                )

            await asyncio.sleep(check_interval)

        logger.error("❌ %s did not become ready within %ss", component.name, max_wait)
        component.error_message = f"Startup timeout ({max_wait}s)"
        component.state = ComponentState.FAILED
        self.save_state()
        return False

    def _spawn_recorded(self, component: ComponentInfo) -> subprocess.Popen:
        """Start and record as one step under the state file's lock; a start that is not recorded is stopped."""
        env, cwd = self._get_component_env_and_cwd(component)
        with exclusive_file_lock(self.startup_state_file):
            # another coordinator may have started it since the sequence began
            if blocked_by_earlier_run(self.startup_state_file, {component.name}, logger):
                raise RuntimeError("an earlier start of it may still be running")
            process = subprocess.Popen(  # nosec B603  # fixed argv from this module, no shell (#19496)
                component.start_command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=cwd,
                start_new_session=True,  # its own process group, so stop reaches its children
            )
            self.processes[component.name] = process
            component.pid = process.pid
            component.pid_started = process_start_id(process.pid)
            if not self.save_state():  # --stop could not find it
                stop_process_group(process)
                raise OSError("its start could not be recorded, so it was stopped")
        return process

    async def start_component(self, component: ComponentInfo) -> bool:
        """Start a single component"""
        logger.info("🚀 Starting component: %s", component.name)
        component.state = ComponentState.STARTING
        component.start_time = time.time()
        self.save_state()

        try:
            if component.start_command:
                logger.info("Executing: %s", " ".join(component.start_command))

                process = self._spawn_recorded(component)

                logger.info("Started %s with PID %s", component.name, component.pid)

                return await self._wait_for_component_health(component, process)
            else:
                logger.info("✅ %s is ready (built-in)", component.name)
                component.state = ComponentState.READY
                component.ready_time = time.time()
                self.save_state()
                return True

        except Exception as e:
            error_msg = f"Failed to start: {str(e)}"
            logger.error("❌ %s failed: %s", component.name, error_msg)
            component.error_message = error_msg
            component.state = ComponentState.FAILED
            self.save_state()
            return False

    async def startup_sequence(self, target_components: Optional[Set[str]] = None) -> bool:
        """Execute the complete startup sequence"""
        if target_components is None:
            target_components = set(self.components.keys())

        logger.info("🎯 Starting AutoBot with state-based startup coordination")
        logger.info("Target components: %s", ", ".join(sorted(target_components)))

        if blocked_by_earlier_run(self.startup_state_file, target_components, logger):  # else all start from PENDING
            return False
        adopt_ready_dependencies(self.startup_state_file, self.components, target_components)

        started_components = set()
        failed_components = set()

        while True:
            # Find components that are ready to start
            ready_to_start = []

            for name, component in self.components.items():
                if (
                    name in target_components
                    and name not in started_components
                    and name not in failed_components
                    and component.state == ComponentState.PENDING
                    and self.check_dependencies_ready(component)
                ):
                    ready_to_start.append(component)

            if not ready_to_start:
                # Check if we're done
                remaining = target_components - started_components - failed_components
                if not remaining:
                    break

                # Check if we're stuck (all remaining components have failed dependencies)
                all_stuck = True
                for name in remaining:
                    component = self.components[name]
                    if self.check_dependencies_ready(component):
                        all_stuck = False
                        break

                if all_stuck:
                    logger.error(
                        "❌ Startup stuck! Remaining components have failed dependencies: %s",
                        remaining,
                    )
                    return False

                # Wait a bit and try again
                logger.info("⏳ Waiting for dependencies...")
                await asyncio.sleep(TimingConstants.SERVICE_STARTUP_DELAY)
                continue

            # Start components in parallel if they don't depend on each other
            tasks = []
            for component in ready_to_start:
                task = asyncio.create_task(self.start_component(component))
                tasks.append((component.name, task))

            # Wait for all to complete
            for name, task in tasks:
                success = await task
                if success:
                    started_components.add(name)
                    logger.info("✅ Component '%s' started successfully", name)
                else:
                    failed_components.add(name)
                    logger.error("❌ Component '%s' failed to start", name)

        # Final status
        total_target = len(target_components)
        successful = len(started_components)
        len(failed_components)

        logger.info("🎯 Startup completed: %s/%s components started", successful, total_target)

        if failed_components:
            logger.error("❌ Failed components: %s", ", ".join(failed_components))
            return False

        logger.info("🎉 All components started successfully!")
        return True

    def stop_all(self):
        """Stop all running processes (Issue #315 - refactored)."""
        logger.info("🛑 Stopping all components...")

        for name, process in self.processes.items():
            try:
                if _terminate_process_gracefully(name, process):
                    self.components[name].state = ComponentState.STOPPED
            except ProcessGroupSurvivedError as e:
                logger.error("%s is still running, its state is unchanged: %s", name, e)
            except Exception as e:
                logger.error("Error stopping %s: %s", name, e)

        self.save_state()
        forget_state_if_idle(self.startup_state_file, logger)

    def stop_recorded(self) -> bool:
        """``--stop``: this process started nothing, so the state file is the only record. True when all stopped."""
        return stop_recorded(self.startup_state_file, logger)


def _show_component_status(coordinator: StartupCoordinator) -> None:
    """Show current status of all components.

    Helper for main (Issue #825).
    """
    coordinator.load_state()
    logger.info("\n🔍 Component Status:")
    for name, comp in coordinator.components.items():
        status_icon = {
            ComponentState.PENDING: "⏳",
            ComponentState.STARTING: "🚀",
            ComponentState.READY: "✅",
            ComponentState.FAILED: "❌",
            ComponentState.STOPPED: "🛑",
        }.get(comp.state, "❓")

        logger.info(
            f"  {status_icon} {name:<12} {comp.state.value:<8} "
            f"PID: {comp.pid or 'N/A':<6} "
            f"Health: {comp.health_status.value}"
        )


def _validate_target_components(coordinator: StartupCoordinator, components: list) -> Optional[set]:
    """Validate and return target components.

    Helper for main (Issue #825).
    """
    if not components:
        return None

    target_components = set(components)
    invalid = target_components - set(coordinator.components.keys())
    if invalid:
        logger.error("Invalid component names: %s", invalid)
        logger.info("Available: %s", ", ".join(coordinator.components.keys()))
        return None

    return target_components


async def _run_periodic_health_checks(coordinator: StartupCoordinator) -> None:
    """Run periodic health checks on ready components.

    Helper for main (Issue #825).
    """
    try:
        while True:
            await asyncio.sleep(TimingConstants.LONG_DELAY)

            for name, component in coordinator.components.items():
                if component.state == ComponentState.READY:
                    healthy = await coordinator.check_health(component)
                    if not healthy:
                        logger.warning("⚠️ Component %s health check failed", name)
    except KeyboardInterrupt:
        pass
    finally:
        coordinator.stop_all()


async def main():
    """Main startup coordinator entry point with argument parsing and signal handling."""
    coordinator = StartupCoordinator()

    def signal_handler(signum, frame):
        """Handle shutdown signals by stopping all components gracefully."""
        logger.info("Received signal %s, shutting down...", signum)
        coordinator.stop_all()
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    import argparse

    parser = argparse.ArgumentParser(description="AutoBot Startup Coordinator")
    parser.add_argument(
        "--components",
        nargs="*",
        help="Specific components to start (default: all)",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show current component status",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Stop all components",
    )

    args = parser.parse_args()

    if args.status:
        _show_component_status(coordinator)
        return

    if args.stop:
        if not coordinator.stop_recorded():
            sys.exit(1)
        return

    target_components = _validate_target_components(coordinator, args.components)
    if args.components and target_components is None:
        return

    success = await coordinator.startup_sequence(target_components)
    if not success:
        logger.error("❌ Startup failed!")
        sys.exit(1)

    logger.info("✅ AutoBot is ready!")

    await _run_periodic_health_checks(coordinator)


if __name__ == "__main__":
    asyncio.run(main())
