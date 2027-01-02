# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for terminal completion service."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.terminal_completion_service import TerminalCompletionService


class TestTerminalCompletionService:
    """Tests for TerminalCompletionService."""

    @pytest.fixture
    def service(self):
        """Create completion service instance."""
        return TerminalCompletionService()

    def test_extract_current_word_simple(self, service) -> None:
        """Extract word at cursor position."""
        result = service._extract_current_word("cd /home/user/Doc", 17)
        assert result == "Doc"

    def test_extract_current_word_empty(self, service) -> None:
        """Empty word at start."""
        result = service._extract_current_word("", 0)
        assert result == ""

    def test_is_first_word_true(self, service) -> None:
        """First word detection - command position."""
        assert service._is_first_word("ls", 2) is True
        assert service._is_first_word("git", 3) is True

    def test_is_first_word_false(self, service) -> None:
        """First word detection - argument position."""
        assert service._is_first_word("cd /home", 8) is False
        assert service._is_first_word("ls -la", 5) is False

    def test_find_common_prefix_single(self, service) -> None:
        """Common prefix with single completion."""
        result = service._find_common_prefix(["Desktop"])
        assert result == "Desktop"

    def test_find_common_prefix_multiple(self, service) -> None:
        """Common prefix with multiple completions."""
        result = service._find_common_prefix(["Desktop", "Documents", "Downloads"])
        assert result == "D"

    def test_find_common_prefix_empty(self, service) -> None:
        """Common prefix with no completions."""
        result = service._find_common_prefix([])
        assert result == ""

    @pytest.mark.asyncio
    async def test_complete_paths_mock(self, service) -> None:
        """Test path completion with mocked compgen."""
        with patch.object(service, "_run_compgen", new_callable=AsyncMock) as mock:
            mock.return_value = ["Desktop", "Documents"]
            with patch("os.path.isdir", return_value=True):
                result = await service._complete_paths("D", "/home/user")
                assert "Desktop/" in result
                assert "Documents/" in result


_SPECIAL_WORDS = [
    "it's",
    'say"hi',
    "a b",
    "$HOME",
    "$(true)",
    "a;b",
    "a`b`",
    "first\nsecond",
    "back\\slash",
    "-n",
]


def _finished_process(stdout: bytes) -> MagicMock:
    proc = MagicMock()
    proc.communicate = AsyncMock(return_value=(stdout, b""))
    proc.returncode = 0
    return proc


class TestCompletionArguments:
    """The typed word is one argument of the completion process."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("word", _SPECIAL_WORDS)
    @pytest.mark.parametrize("method", ["_complete_commands", "_complete_env_vars"])
    async def test_special_characters_stay_in_one_argument(self, method, word) -> None:
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_finished_process(b""))) as start:
            await getattr(TerminalCompletionService(), method)(word, {"PATH": "/usr/bin"})

        argv = start.call_args.args
        assert argv[:4] == ("bash", "--norc", "--noprofile", "-c")
        assert argv[5:] == ("bash", word)
        assert '-- "$1"' in argv[4]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("word", _SPECIAL_WORDS)
    async def test_path_with_special_characters_stays_in_one_argument(self, word) -> None:
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_finished_process(b""))) as start:
            await TerminalCompletionService()._complete_paths(word, "/home/user")

        assert start.call_args.args[5:] == ("bash", word)
        assert start.call_args.kwargs["cwd"] == "/home/user"
        assert start.call_args.kwargs["start_new_session"] is True

    @pytest.mark.asyncio
    async def test_ordinary_word_completes(self) -> None:
        process = _finished_process(b"echo\nenable\n")
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=process)):
            result = await TerminalCompletionService().get_completions("e", 1, "/home/user", {"PATH": "/usr/bin"})

        assert result.completions == ["echo", "enable"]
        assert result.common_prefix == "e"
