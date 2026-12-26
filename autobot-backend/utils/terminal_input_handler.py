# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Terminal Input Handler for AutoBot

Provides non-blocking terminal input handling that works in both interactive
and automated testing environments, preventing test timeouts and CI/CD failures.
"""

import asyncio
import queue
import re
import sys
import threading
from contextlib import contextmanager
from typing import Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_config import config
from constants.network_constants import NetworkConstants
from utils.service_registry import get_service_url

logger = get_logger(__name__)

# Issue #380: Module-level frozensets for prompt pattern matching
_YES_NO_KEYWORDS = frozenset({"yes", "no", "y/n"})

# Words that introduce a numbered selection. Module-level frozenset for the same
# reason as _YES_NO_KEYWORDS (#380), and used by _generate_intelligent_default.
_CHOICE_KEYWORDS = frozenset({"choice", "choose", "option", "select"})

# The second half of that test: an enumerated range in parentheses -- "(1-5)",
# "(3)". These four keywords are generic enough that pairing them with "any
# digit anywhere in the prompt" claimed prompts meant for the branches below:
# "Select a config file (1 of 3):" and "Select the port to use:" would both have
# answered with a bare digit instead of a path or a port. A parenthesised range
# is a menu and nothing else, which is why this branch still runs first, and the
# answer is taken from inside the range rather than from the prompt at large.
_ENUMERATED_RANGE = re.compile(r"\(\s*(\d+)\s*(?:-\s*\d+\s*)?\)")

# Import configuration for fallback defaults
try:
    from config import config_manager

    _config_available = True
except ImportError:
    _config_available = False


def _get_config_default(key: str, fallback: str) -> str:
    """The ``terminal_input`` setting *key*, or *fallback* when it is not configured or cannot be read."""
    if not _config_available:
        return fallback
    try:
        value = (config_manager.get_config_section("terminal_input") or {}).get(key)
    except Exception:
        logger.warning("Could not read terminal_input.%s, using its default", key, exc_info=True)
        return fallback
    return fallback if value in (None, "") else str(value)


class InputTimeoutError(Exception):
    """Raised when input operation times out."""


class TerminalInputHandler:
    """
    Handles terminal input in a way that's compatible with both interactive
    and automated testing environments.
    """

    def __init__(self):
        """Initialize terminal input handler with testing detection."""
        self.is_testing = self._detect_testing_environment()
        self.default_responses: Dict[str, str] = {}
        self.input_queue = queue.Queue()
        self.mock_responses = []
        self._mock_index = 0

    def _detect_testing_environment(self) -> bool:
        """Detect if we're running in a testing environment."""
        # Check various indicators of testing environment
        testing_indicators = [
            "pytest" in sys.modules,
            "unittest" in sys.modules,
            bool(config.misc.pytest_current_test),
            bool(config.misc.ci),
            bool(config.misc.github_actions),
            bool(config.misc.jenkins_url),
            bool(config.misc.travis),
            "--test" in sys.argv,
            "--automated" in sys.argv,
            not sys.stdin.isatty(),  # Not attached to a terminal
        ]

        return any(testing_indicators)

    def set_default_response(self, prompt_pattern: str, response: str):
        """
        Set a default response for a specific prompt pattern.

        Args:
            prompt_pattern: Pattern to match in the prompt
            response: Default response to return
        """
        self.default_responses[prompt_pattern.lower()] = response

    def set_mock_responses(self, responses: List[str]):
        """
        Set a sequence of mock responses for testing.

        Args:
            responses: List of responses to return in order
        """
        self.mock_responses = responses
        self._mock_index = 0

    def get_input(self, prompt: str = "", timeout: float = None, default: str = "") -> str:
        """
        Get input from user with timeout and testing support.

        Args:
            prompt: Prompt to display to user
            timeout: Timeout in seconds (ignored in testing, uses environment default if None)
            default: Default value to return if no input

        Returns:
            User input string

        Raises:
            InputTimeoutError: If timeout exceeded in interactive mode
        """
        # Use environment default for timeout if not specified
        if timeout is None:
            timeout = float(config.misc.input_timeout or 30.0)

        # In testing mode, return mock or default responses
        if self.is_testing:
            return self._get_testing_response(prompt, default)

        # Interactive mode - use timeout
        try:
            return self._get_interactive_input(prompt, timeout, default)
        except KeyboardInterrupt:
            logger.info("Operation cancelled by user")
            return default

    def _get_testing_response(self, prompt: str, default: str) -> str:
        """Get response in testing environment."""
        # Use mock responses if available
        if self.mock_responses and self._mock_index < len(self.mock_responses):
            response = self.mock_responses[self._mock_index]
            self._mock_index += 1
            logger.debug("Mock response for '%s': %s", prompt, response)
            return response

        # Check for pattern-based default responses
        prompt_lower = prompt.lower()
        for pattern, response in self.default_responses.items():
            if pattern in prompt_lower:
                logger.debug("Default response for '%s': %s", prompt, response)
                return response

        # Return default or reasonable fallback
        if default:
            logger.debug("Using default for '%s': %s", prompt, default)
            return default

        # Intelligent defaults based on prompt content
        return self._generate_intelligent_default(prompt)

    def _get_prompt_pattern_defaults(self) -> list:
        """Get prompt pattern to default value mappings (Issue #315)."""
        return [
            # (keywords_to_match, config_value_or_None, config_key, fallback)
            (("yes", "no", "y/n"), None, None, "y"),
            (("command",), config.misc.default_command, "default_command", "help"),
            (
                ("file", "path"),
                config.misc.test_file_path,
                "test_file_path",
                "/tmp/test_file",  # nosec B108
            ),
            (("name",), config.misc.test_user_name, "test_user_name", "test_user"),
            (
                ("port",),
                config.misc.default_port,
                "default_port",
                str(NetworkConstants.AI_STACK_PORT),
            ),
            (("host",), config.misc.default_host, "default_host", "localhost"),
        ]

    def _generate_intelligent_default(self, prompt: str) -> str:
        """Generate intelligent default responses based on prompt content (Issue #315)."""
        prompt_lower = prompt.lower()

        # Check yes/no pattern first - Issue #380: Use module-level frozenset
        if any(word in prompt_lower for word in _YES_NO_KEYWORDS):
            return "y"

        # Check numbered-menu pattern: a choice keyword AND an enumerated range.
        # #14927: this matched only the literal word "choice", so
        # "Select option (1-5):" fell through every branch below and returned ""
        # -- not a selectable value. The gap has been live since #315 because the
        # test that covers it sat in a class pytest could not collect, so it never
        # ran. A numbered selection is phrased at least as often with "select" or
        # "option" as with "choice". See _ENUMERATED_RANGE for why the range, and
        # not a loose digit scan, is what admits a prompt to this branch.
        if any(word in prompt_lower for word in _CHOICE_KEYWORDS):
            enumerated = _ENUMERATED_RANGE.search(prompt)
            if enumerated:
                return enumerated.group(1)

        # Check command pattern (requires both keywords)
        if "enter" in prompt_lower and "command" in prompt_lower:
            return config.misc.default_command or _get_config_default("default_command", "help")

        # Check other patterns via lookup table (Issue #315)
        for (
            keywords,
            config_value,
            config_key,
            fallback,
        ) in self._get_prompt_pattern_defaults():
            if config_value is not None and any(kw in prompt_lower for kw in keywords):
                return config_value or _get_config_default(config_key, fallback)

        return ""  # Empty string for unknown prompts

    def _get_interactive_input(self, prompt: str, timeout: float, default: str) -> str:
        """Get input in interactive mode with timeout."""
        if timeout <= 0:
            # No timeout, use regular input
            try:
                response = input(prompt).strip()
                return response if response else default
            except EOFError:
                return default

        # Use threading for timeout support
        input_queue = queue.Queue()

        def input_thread():
            """Threaded input handler with queue communication."""
            try:
                response = input(prompt).strip()
                input_queue.put(response if response else default)
            except EOFError:
                input_queue.put(default)
            except Exception as e:
                input_queue.put(f"ERROR: {e}")

        # Start input thread
        thread = threading.Thread(target=input_thread)
        thread.daemon = True
        thread.start()

        # Wait for input with timeout
        try:
            response = input_queue.get(timeout=timeout)
            if response.startswith("ERROR:"):
                logger.warning("Input error: %s", response)
                return default
            return response
        except queue.Empty:
            raise InputTimeoutError(f"Input timeout after {timeout} seconds")

    async def get_input_async(self, prompt: str = "", timeout: float = None, default: str = "") -> str:
        """
        Asynchronous version of get_input.

        Args:
            prompt: Prompt to display
            timeout: Timeout in seconds (uses environment default if None)
            default: Default response

        Returns:
            User input string
        """
        # Use environment default for timeout if not specified
        if timeout is None:
            timeout = float(config.misc.input_timeout or 30.0)

        if self.is_testing:
            return self._get_testing_response(prompt, default)

        # Run input in thread pool to avoid blocking event loop
        try:
            return await asyncio.get_running_loop().run_in_executor(
                None, lambda: self.get_input(prompt, timeout, default)
            )
        except InputTimeoutError:
            logger.warning("Async input timeout for prompt: %s", prompt)
            return default

    @contextmanager
    def mock_input_context(self, responses: List[str]):
        """
        Context manager for mocking input in tests.

        Args:
            responses: List of responses to return
        """
        old_responses = self.mock_responses.copy()
        old_index = self._mock_index

        try:
            self.set_mock_responses(responses)
            yield self
        finally:
            self.mock_responses = old_responses
            self._mock_index = old_index

    def configure_for_testing(
        self,
        responses: List[str] | None = None,
        defaults: Dict[str, str] | None = None,
    ):
        """
        Configure handler for testing environment.

        Args:
            responses: Mock responses to use
            defaults: Default responses for prompt patterns
        """
        self.is_testing = True

        if responses:
            self.set_mock_responses(responses)

        if defaults:
            self.default_responses.update(defaults)


get_terminal_input_handler = lazy_singleton(TerminalInputHandler)


def safe_input(prompt: str = "", timeout: float = None, default: str = "") -> str:
    """
    Safe input function that works in both interactive and testing environments.

    This function should be used instead of the built-in input() to prevent
    test timeouts and provide consistent behavior across environments.

    Args:
        prompt: Prompt to display to user
        timeout: Timeout in seconds (ignored in testing
            environments, uses environment default if None)
        default: Default value to return if no input or timeout

    Returns:
        User input string or default
    """
    # Use environment default for timeout if not specified
    if timeout is None:
        timeout = float(config.misc.input_timeout or 30.0)

    handler = get_terminal_input_handler()
    try:
        return handler.get_input(prompt, timeout, default)
    except InputTimeoutError:
        logger.warning("Input timeout for prompt: %s", prompt)
        return default


async def safe_input_async(prompt: str = "", timeout: float = None, default: str = "") -> str:
    """
    Asynchronous safe input function.

    Args:
        prompt: Prompt to display
        timeout: Timeout in seconds (uses environment default if None)
        default: Default response

    Returns:
        User input string or default
    """
    # Use environment default for timeout if not specified
    if timeout is None:
        timeout = float(config.misc.input_timeout or 30.0)

    handler = get_terminal_input_handler()
    return await handler.get_input_async(prompt, timeout, default)


@contextmanager
def mock_terminal_input(responses: List[str]):
    """
    Context manager for mocking terminal input in tests.

    Usage:
        with mock_terminal_input(['y', '1', 'test_name']):
            # Code that uses safe_input() will get these responses
            pass

    Args:
        responses: List of responses to return in order
    """
    handler = get_terminal_input_handler()
    with handler.mock_input_context(responses):
        yield


def configure_testing_defaults():
    """Configure common default responses for testing."""
    handler = get_terminal_input_handler()

    # Common testing defaults - use configuration-driven fallbacks
    testing_defaults = {
        "yes/no": config.misc.default_yes_no or _get_config_default("default_yes_no", "y"),
        "y/n": config.misc.default_yes_no or _get_config_default("default_yes_no", "y"),
        "continue": config.misc.default_continue or _get_config_default("default_continue", "y"),
        "choice": config.misc.default_choice or _get_config_default("default_choice", "1"),
        "select": config.misc.default_choice or _get_config_default("default_choice", "1"),
        "enter your choice": config.misc.default_choice or _get_config_default("default_choice", "1"),
        "command": config.misc.default_command or _get_config_default("default_command", "help"),
        "filename": config.misc.test_filename or _get_config_default("test_filename", "test_file.txt"),
        "path": config.misc.test_path or _get_config_default("test_path", "/tmp/test"),  # nosec B108
        "name": config.misc.test_user_name or _get_config_default("test_user_name", "test_user"),
        "port": str(config.port.aistack) or _get_config_default("default_port", str(NetworkConstants.AI_STACK_PORT)),
        "host": config.vm.aistack or _get_config_default("default_host", NetworkConstants.AI_STACK_VM_IP),
        "url": get_service_url("ai-stack"),
        "email": config.misc.test_email or _get_config_default("test_email", "test@example.com"),
    }

    handler.default_responses.update(testing_defaults)


# Monkey patch for backward compatibility
def patch_builtin_input():
    """
    Monkey patch the built-in input function to use safe_input.

    This should be called early in test initialization to ensure
    all input() calls use the safe version.
    """
    import builtins

    original_input = builtins.input

    def patched_input(prompt=""):
        """Replacement input function with timeout support."""
        timeout = float(config.misc.input_timeout or 30.0)
        return safe_input(prompt, timeout=timeout, default="")

    builtins.input = patched_input
    return original_input


def restore_builtin_input(original_input):
    """Restore the original input function."""
    import builtins

    builtins.input = original_input
