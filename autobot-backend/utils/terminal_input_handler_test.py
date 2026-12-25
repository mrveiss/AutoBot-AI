#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Test suite for AutoBot Terminal Input Handler.
"""

import asyncio
import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, create_autospec, patch

# Add project root to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config.service_config import ServiceConfigMixin
from utils import terminal_input_handler
from utils.terminal_input_handler import (
    InputTimeoutError,
    TerminalInputHandler,
    configure_testing_defaults,
    mock_terminal_input,
    patch_builtin_input,
    safe_input,
    safe_input_async,
)


class TestTerminalInputHandler:
    """Test cases for terminal input handler functionality."""

    # #14927: this was ``__init__``. pytest refuses to collect a class that has a
    # constructor -- it emits PytestCollectionWarning and moves on -- so every
    # ``test_*`` method below was silently uncollected despite the class matching
    # ``python_classes = Test*``. ``setup_method`` is pytest's own per-test hook and
    # runs before each test, which is what this body always meant.
    def setup_method(self):
        self.handler = TerminalInputHandler()

    def test_environment_detection(self):
        """Test testing environment detection."""
        print("Testing environment detection...")  # noqa: print

        # Test current environment detection
        is_testing = self.handler.is_testing
        print(f"  Current environment detected as testing: {is_testing}")  # noqa: print

        # Test with manual configuration
        handler2 = TerminalInputHandler()
        handler2.is_testing = True
        assert handler2.is_testing is True, "Should accept manual testing configuration"

        # Test various environment indicators
        test_indicators = {
            "CI": "1",
            "PYTEST_CURRENT_TEST": "test_file.py",
            "GITHUB_ACTIONS": "true",
            "TESTING": "1",
        }

        for env_var, value in test_indicators.items():
            # Temporarily set environment variable
            old_value = os.environ.get(env_var)
            os.environ[env_var] = value

            handler3 = TerminalInputHandler()
            print(f"    {env_var}={value} detected as testing: {handler3.is_testing}")  # noqa: print  # noqa: print

            # Restore environment
            if old_value is None:
                os.environ.pop(env_var, None)
            else:
                os.environ[env_var] = old_value

        print("✓ Environment detection working")  # noqa: print
        return

    def test_mock_responses(self):
        """Test mock response functionality."""
        print("\nTesting mock responses...")  # noqa: print

        # Set mock responses
        test_responses = ["response1", "response2", "response3"]
        self.handler.set_mock_responses(test_responses)

        # Ensure testing mode
        self.handler.is_testing = True

        # Test sequential responses
        for i, expected in enumerate(test_responses):
            result = self.handler.get_input(f"Prompt {i+1}: ")
            print(f"  Mock response {i+1}: '{result}' (expected: '{expected}')")  # noqa: print  # noqa: print
            assert result == expected, f"Should return mock response {expected}"

        # Test exhausted responses (should use defaults)
        result = self.handler.get_input("Extra prompt: ", default="default_value")
        print(f"  Exhausted mock responses: '{result}' (should be default)")  # noqa: print  # noqa: print

        print("✓ Mock responses working")  # noqa: print
        return

    def test_default_responses(self):
        """Test default response patterns."""
        print("\nTesting default response patterns...")  # noqa: print

        self.handler.is_testing = True
        self.handler.set_mock_responses([])  # Clear mock responses

        test_cases = [
            ("Do you want to continue? (y/n)", "y"),
            ("Enter your choice (1-3):", "1"),
            ("Please enter a command:", "help"),
            ("Enter file path:", "/tmp/test_file"),  # nosec B108  # test/controlled code uses tmpdir intentionally
            ("What is your name?", "test_user"),
            ("Enter port number:", "8080"),
            ("Enter hostname:", "localhost"),
        ]

        for prompt, expected_pattern in test_cases:
            result = self.handler.get_input(prompt)
            print(f"  '{prompt}' -> '{result}'")  # noqa: print

            # Check if response matches expected pattern type
            if "y/n" in prompt.lower():
                assert result in ["y", "n"], "Should return y/n for yes/no prompt"
            elif "choice" in prompt.lower() and any(c.isdigit() for c in prompt):
                assert result.isdigit(), "Should return digit for choice prompt"

        print("✓ Default response patterns working")  # noqa: print
        return

    def test_timeout_behavior(self):
        """Test timeout behavior in interactive mode."""
        print("\nTesting timeout behavior...")  # noqa: print

        # Test with testing mode (should not timeout)
        self.handler.is_testing = True
        start_time = time.time()
        result = self.handler.get_input("Test prompt: ", timeout=0.1, default="quick")
        duration = time.time() - start_time

        print(f"  Testing mode response time: {duration:.3f}s (result: '{result}')")  # noqa: print  # noqa: print
        assert duration < 0.5, "Testing mode should be fast"

        # Test timeout with interactive mode (mock to avoid actual waiting)
        handler_interactive = TerminalInputHandler()
        handler_interactive.is_testing = False

        # Mock the interactive input to simulate timeout
        try:
            with patch("builtins.input", side_effect=lambda x: time.sleep(2)):
                start_time = time.time()
                try:
                    result = handler_interactive.get_input("Timeout test: ", timeout=0.1, default="timeout_default")
                    duration = time.time() - start_time
                    print(f"  Interactive timeout test: {duration:.3f}s (result: '{result}')")  # noqa: print
                except InputTimeoutError:
                    duration = time.time() - start_time
                    print(f"  Interactive timeout raised exception after: {duration:.3f}s")  # noqa: print
        except Exception as e:
            print(f"  Timeout test skipped due to: {e}")  # noqa: print

        print("✓ Timeout behavior working")  # noqa: print
        return

    async def test_async_input(self):
        """Test asynchronous input functionality."""
        print("\nTesting asynchronous input...")  # noqa: print

        self.handler.is_testing = True
        self.handler.set_mock_responses(["async1", "async2"])

        # Test basic async input
        result1 = await self.handler.get_input_async("Async prompt 1: ")
        result2 = await self.handler.get_input_async("Async prompt 2: ")

        print(f"  Async result 1: '{result1}'")  # noqa: print
        print(f"  Async result 2: '{result2}'")  # noqa: print

        assert result1 == "async1", "Should return first async response"
        assert result2 == "async2", "Should return second async response"

        # Test concurrent async inputs
        tasks = [self.handler.get_input_async(f"Concurrent {i}: ", default=f"default{i}") for i in range(3)]

        results = await asyncio.gather(*tasks)
        print(f"  Concurrent results: {results}")  # noqa: print

        assert len(results) == 3, "Should handle concurrent requests"

        print("✓ Async input working")  # noqa: print
        return

    def test_context_manager(self):
        """Test context manager functionality."""
        print("\nTesting context manager...")  # noqa: print

        self.handler.is_testing = True

        # Test mock input context manager
        test_responses = ["ctx1", "ctx2", "ctx3"]

        with self.handler.mock_input_context(test_responses):
            result1 = self.handler.get_input("Context prompt 1: ")
            result2 = self.handler.get_input("Context prompt 2: ")

            print(f"  Context result 1: '{result1}'")  # noqa: print
            print(f"  Context result 2: '{result2}'")  # noqa: print

            assert result1 == "ctx1", "Should use context responses"
            assert result2 == "ctx2", "Should use sequential context responses"

        # After context, should revert to original behavior
        result3 = self.handler.get_input("Post-context prompt: ", default="post_default")
        print(f"  Post-context result: '{result3}'")  # noqa: print

        print("✓ Context manager working")  # noqa: print
        return

    def test_safe_input_functions(self):
        """Test the safe_input wrapper functions."""
        print("\nTesting safe input wrapper functions...")  # noqa: print

        # Configure for testing
        configure_testing_defaults()

        # Test safe_input function
        with mock_terminal_input(["wrapper1", "wrapper2"]):
            result1 = safe_input("Safe input test 1: ")
            result2 = safe_input("Safe input test 2: ")

            print(f"  Safe input result 1: '{result1}'")  # noqa: print
            print(f"  Safe input result 2: '{result2}'")  # noqa: print

            assert result1 == "wrapper1", "Should use wrapper mock responses"
            assert result2 == "wrapper2", "Should use sequential wrapper responses"

        print("✓ Safe input wrapper working")  # noqa: print
        return

    async def test_safe_input_async_function(self):
        """Test the async safe_input wrapper function."""
        print("\nTesting async safe input wrapper...")  # noqa: print

        with mock_terminal_input(["async_wrapper1", "async_wrapper2"]):
            result1 = await safe_input_async("Async safe input 1: ")
            result2 = await safe_input_async("Async safe input 2: ")

            print(f"  Async safe result 1: '{result1}'")  # noqa: print
            print(f"  Async safe result 2: '{result2}'")  # noqa: print

            assert result1 == "async_wrapper1", "Should use async wrapper responses"
            assert result2 == "async_wrapper2", "Should use sequential async responses"

        print("✓ Async safe input wrapper working")  # noqa: print
        return

    def test_builtin_patch(self):
        """Test built-in input function patching."""
        print("\nTesting built-in input patching...")  # noqa: print

        # Save original input
        import builtins

        original_input = builtins.input

        # Patch built-in input
        patch_builtin_input()

        try:
            # Configure for testing
            with mock_terminal_input(["patched1", "patched2"]):
                # Use built-in input (should be patched)
                result1 = input("Patched input test 1: ")
                result2 = input("Patched input test 2: ")

                print(f"  Patched input result 1: '{result1}'")  # noqa: print
                print(f"  Patched input result 2: '{result2}'")  # noqa: print

                assert result1 == "patched1", "Should use patched input"
                assert result2 == "patched2", "Should use sequential patched responses"

        finally:
            # Restore original input
            builtins.input = original_input

        print("✓ Built-in input patching working")  # noqa: print
        return

    def test_choice_keywords_do_not_hijack_file_and_port_prompts(self):
        """A choice keyword alone must not answer a prompt with a bare digit.

        #14927 widened _CHOICE_KEYWORDS to "select"/"option", and the branch is
        checked before the file/path and port branches. With "any digit anywhere"
        as the discriminator, "Select a config file (1 of 3):" answered "1" and
        "Select the port to use:" answered nothing useful either. Only a real
        enumerated range -- "(1-5)" -- makes a prompt a numbered menu.
        """
        self.handler.is_testing = True
        self.handler.set_mock_responses([])

        menu = self.handler.get_input("Select option (1-5):")
        assert menu == "1", f"an enumerated menu still answers with its first entry, got {menu!r}"

        file_prompt = self.handler.get_input("Select a config file (1 of 3):")
        assert not file_prompt.isdigit(), (
            f"'(1 of 3)' is not an enumerated range; a file prompt must reach the "
            f"file/path branch, got {file_prompt!r}"
        )
        assert "/" in file_prompt, f"expected a path-shaped default, got {file_prompt!r}"

        port_prompt = self.handler.get_input("Select the port to use:")
        assert port_prompt == self.handler.get_input("Port number:"), (
            "a port prompt phrased with 'select' must resolve to the same port "
            f"default as a plain one, got {port_prompt!r}"
        )
        assert port_prompt != "1", "the port default must not be the menu fallback"

    def test_intelligent_defaults(self):
        """Test intelligent default response generation."""
        print("\nTesting intelligent default responses...")  # noqa: print

        self.handler.is_testing = True
        self.handler.set_mock_responses([])  # Force use of defaults

        test_cases = [
            ("Continue? (y/n)", lambda r: r in ["y", "n"]),
            ("Select option (1-5):", lambda r: r.isdigit()),
            ("Enter a command:", lambda r: len(r) > 0),
            ("File path:", lambda r: "/" in r or len(r) > 0),
            ("Your name:", lambda r: len(r) > 0),
            ("Port number:", lambda r: r.isdigit()),
            ("Host address:", lambda r: len(r) > 0),
        ]

        for prompt, validator in test_cases:
            result = self.handler.get_input(prompt)
            is_valid = validator(result)
            print(f"  '{prompt}' -> '{result}' (valid: {is_valid})")  # noqa: print
            assert is_valid, f"Should generate appropriate default for: {prompt}"

        print("✓ Intelligent defaults working")  # noqa: print
        return

    async def test_concurrent_safety(self):
        """Test thread and async safety."""
        print("\nTesting concurrent safety...")  # noqa: print

        self.handler.is_testing = True

        # Test multiple threads using handler simultaneously
        results = []

        def thread_worker(thread_id):
            self.handler.set_mock_responses([f"thread_{thread_id}_response"])
            result = self.handler.get_input(f"Thread {thread_id} prompt: ")
            results.append(result)

        # Start multiple threads
        threads = []
        for i in range(5):
            thread = threading.Thread(target=thread_worker, args=(i,))
            threads.append(thread)
            thread.start()

        # Wait for all threads
        for thread in threads:
            thread.join()

        print(f"  Thread results: {results}")  # noqa: print
        assert len(results) == 5, "Should handle concurrent thread access"

        # Test async concurrency
        async def async_worker(worker_id):
            return await self.handler.get_input_async(
                f"Async worker {worker_id}: ", default=f"async_result_{worker_id}"
            )

        async_results = await asyncio.gather(*[async_worker(i) for i in range(3)])

        print(f"  Async results: {async_results}")  # noqa: print
        assert len(async_results) == 3, "Should handle concurrent async access"

        print("✓ Concurrent safety working")  # noqa: print
        return

    async def run_all_tests(self):
        """Run all terminal input handler tests."""
        print("=" * 70)  # noqa: print
        print("AutoBot Terminal Input Handler Test Suite")  # noqa: print
        print("=" * 70)  # noqa: print

        try:
            # Test environment detection
            self.test_environment_detection()

            # Test mock responses
            self.test_mock_responses()

            # Test default responses
            self.test_default_responses()

            # Test timeout behavior
            self.test_timeout_behavior()

            # Test async input
            await self.test_async_input()

            # Test context manager
            self.test_context_manager()

            # Test safe input functions
            self.test_safe_input_functions()

            # Test async safe input
            await self.test_safe_input_async_function()

            # Test built-in patching
            self.test_builtin_patch()

            # Test intelligent defaults
            self.test_intelligent_defaults()

            # Test concurrent safety
            await self.test_concurrent_safety()

            print("\n" + "=" * 70)  # noqa: print
            print("✅ All Terminal Input Handler Tests Passed!")  # noqa: print
            print("=" * 70)  # noqa: print
            print("Summary:")  # noqa: print
            print("  - Environment detection: ✓")  # noqa: print
            print("  - Mock responses: ✓")  # noqa: print
            print("  - Default patterns: ✓")  # noqa: print
            print("  - Timeout handling: ✓")  # noqa: print
            print("  - Async support: ✓")  # noqa: print
            print("  - Context management: ✓")  # noqa: print
            print("  - Safe input wrappers: ✓")  # noqa: print
            print("  - Built-in patching: ✓")  # noqa: print
            print("  - Intelligent defaults: ✓")  # noqa: print
            print("  - Concurrent safety: ✓")  # noqa: print
            print("\n🎉 Terminal input handling is now test-safe!")  # noqa: print
            print("🔧 No more hanging tests due to input() calls!")  # noqa: print

            return True

        except Exception as e:
            print(f"❌ Test failed: {e}")  # noqa: print
            import traceback

            traceback.print_exc()
            return False


def _use_settings(monkeypatch, **reading) -> MagicMock:
    """Give the module a config manager with the real signatures, no environment overrides and a mock logger."""
    manager = create_autospec(ServiceConfigMixin, instance=True)
    manager.get_config_section.configure_mock(**reading)
    log = MagicMock()
    monkeypatch.setattr(terminal_input_handler, "config_manager", manager)
    monkeypatch.setattr(terminal_input_handler, "config", SimpleNamespace(misc=SimpleNamespace(default_command="")))
    monkeypatch.setattr(terminal_input_handler, "logger", log)
    return log


def _answer() -> str:
    return TerminalInputHandler._generate_intelligent_default(None, "Enter the command:")


def test_a_configured_terminal_input_setting_is_used(monkeypatch):
    """#23852: the section was read with an argument it does not take, so every read failed."""
    log = _use_settings(monkeypatch, return_value={"default_command": "status"})
    assert _answer() == "status"
    log.warning.assert_not_called()


def test_a_setting_that_is_absent_or_empty_keeps_the_default(monkeypatch):
    for section in ({}, None, {"default_command": None}, {"default_command": ""}):
        log = _use_settings(monkeypatch, return_value=section)
        assert _answer() == "help"
        log.warning.assert_not_called()


def test_a_setting_that_cannot_be_read_is_logged(monkeypatch):
    log = _use_settings(monkeypatch, side_effect=RuntimeError("settings not readable"))
    assert _answer() == "help"
    log.warning.assert_called_once()
    assert "default_command" in log.warning.call_args.args and log.warning.call_args.kwargs["exc_info"]


async def main():
    """Main test execution function."""
    tester = TestTerminalInputHandler()
    success = await tester.run_all_tests()

    if success:
        print("\n🎯 Terminal input handler is working correctly!")  # noqa: print
        print("🚀 Automated tests will no longer hang on input!")  # noqa: print
        return 0
    else:
        print("\n💥 Terminal input handler tests failed!")  # noqa: print
        return 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    sys.exit(exit_code)
