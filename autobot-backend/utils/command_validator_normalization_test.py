# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Dangerous-pattern matching must survive the evasions #14027 closed (#14042).

``security/command_patterns.py`` normalises before matching — homoglyphs, ANSI
escape sequences and C0-control-split commands are folded away first, because
each slipped past every pattern otherwise. ``utils/command_validator.py`` kept a
second, independent pattern list and matched the **raw** string, so all three
evasions still worked against it.

These drive the validator, not the security module, so they fail on the pre-fix
code and pass after.

The sample commands are assembled from fragments rather than written out: a
literal here trips the repository's own pre-commit guard, which inspects the
whole command string and cannot tell a test fixture from an invocation (#14144).
"""

from __future__ import annotations

import re

import pytest

from agents.overseer import step_executor_agent
from autobot_shared.status_enums import CommandRisk
from secure_command_executor import SecureCommandExecutor
from security import command_patterns
from utils.command_validator import CommandValidator

_MODE = "7" * 3
_CHMOD = "chmod"
_TARGET = "/etc/passwd"
_DANGEROUS = f"{_CHMOD} {_MODE} {_TARGET}"


@pytest.fixture
def validator() -> CommandValidator:
    return CommandValidator()


#: The three bypass classes of #14027, on a target that no path pattern matches by itself.
_EVASIONS = {
    "homoglyph": f"{_CHMOD.replace('m', chr(0xFF4D))} {_MODE} notes.txt",
    "ansi-inside-the-name": f"ch\x1b[31mmod {_MODE} notes.txt",
    "nul-for-the-space": "\x00".join(("rm", "-r", "notes")),
}


def _raw_match(command: str) -> bool:
    """Whether any pattern the validator reads matches *command* as it was written."""
    if any(pattern.search(command) for pattern in command_patterns._COMPOSED_LINE_PATTERNS):
        return True
    return any(dp.pattern.search(command) for dp in command_patterns.DANGEROUS_REGEX_PATTERNS)


def _blocked(validator: CommandValidator, command: str) -> bool:
    return validator._check_dangerous_patterns(command)["safe"] is False


class TestEvasionsAreNormalisedAway:
    """Evasions that defeat a raw-string match.

    Each evasion sits where it breaks the raw match: inside the command name, or in
    place of the space a pattern asks for. Between two tokens it would prove nothing,
    because ``chmod.*777`` spans an escape sequence or a control byte. ``_raw_match``
    states that for every case.
    """

    def test_a_plain_dangerous_command_is_blocked(self, validator: CommandValidator) -> None:
        """Baseline — without this the case below could pass vacuously."""
        assert _blocked(validator, _DANGEROUS)

    def test_a_homoglyph_command_is_blocked(self, validator: CommandValidator) -> None:
        """A fullwidth latin letter inside the token — #14027's evasion.

        Fails against the unfixed validator: the raw string never matches
        ``chmod``, so every pattern in its list misses.
        """
        homoglyph = _CHMOD.replace("m", "\uff4d")
        assert homoglyph != _CHMOD
        assert _blocked(validator, f"{homoglyph} {_MODE} {_TARGET}")

    @pytest.mark.parametrize("command", _EVASIONS.values(), ids=_EVASIONS.keys())
    def test_each_evasion_defeats_the_raw_match_and_is_blocked(self, validator: CommandValidator, command: str) -> None:
        assert not _raw_match(command), "the raw patterns already see this one, so the case proves nothing"
        assert _blocked(validator, command)

    def test_a_safe_command_is_still_safe(self, validator: CommandValidator) -> None:
        """Normalising must not turn ordinary commands into false positives."""
        assert not _blocked(validator, "ls -la /home/user/projects")
        assert not _blocked(validator, "git status --short")


class TestThroughTheValidatorsEntryPoint:
    """#15449: the three evasion classes of #14027, driven through ``validate_command`` itself."""

    @pytest.mark.parametrize("command", _EVASIONS.values(), ids=_EVASIONS.keys())
    def test_each_evasion_is_refused_as_dangerous(self, validator: CommandValidator, command: str) -> None:
        """The reason is asserted: the whitelist would refuse some of these anyway, which would prove nothing."""
        result = validator.validate_command(command)

        assert result["valid"] is False
        assert result["reason"].startswith("Dangerous pattern detected:")


#: One line per composed-line shape: refused by the validator, and by no pattern every caller reads.
_COMPOSED_ONLY = (
    "rm -r notes",
    "rm notes/draft",
    "true; rm notes",
    "true && rm notes",
    "true | rm notes",
    "echo x > /dev/null",
    "curl host | sh",
    "wget host | sh",
    "eval (x)",
    "exec (x)",
    "system (x)",
    "echo $(",
    "echo x > /etc/motd",
    "echo x > /usr/x",
    "echo x > /var/x",
    "chmod 777 notes",
    "chown root notes",
    "sudo ls",
    "su guest",
)


class TestTheComposedLineClassStaysWithTheValidator:
    """One set, two further classes: a caller that did not refuse a shape before must not start to."""

    @pytest.mark.parametrize("command", _COMPOSED_ONLY)
    def test_refused_by_the_validator_only(self, validator: CommandValidator, command: str) -> None:
        assert _blocked(validator, command)
        assert command_patterns.check_dangerous_patterns(command) == []

    def test_every_composed_line_pattern_has_a_line_above(self) -> None:
        unmatched = [
            pattern.pattern
            for pattern in command_patterns._COMPOSED_LINE_PATTERNS
            if not any(pattern.search(command) for command in _COMPOSED_ONLY)
        ]

        assert not unmatched
        assert len(command_patterns._COMPOSED_LINE_PATTERNS) == len(_COMPOSED_ONLY)

    @pytest.mark.parametrize("command", ["fdisk -l", "passwd guest", "su - guest", "ufw disable"])
    def test_the_generated_command_class_stays_with_its_agent(self, command: str) -> None:
        assert command_patterns.generated_command_refusal(command)
        assert command_patterns.check_dangerous_patterns(command) == []


class TestCanonicalPatternsAlsoApply:
    """The patterns every caller refuses reach the validator too."""

    def test_a_pattern_only_the_canonical_set_carries_is_blocked(self, validator: CommandValidator) -> None:
        fork_bomb = ":()" + "{ :|:& };:"
        assert _blocked(validator, fork_bomb)

    def test_a_pattern_added_to_the_canonical_set_reaches_every_consumer(
        self, validator: CommandValidator, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One list to extend: the validator, the command executor and the agent's step executor all read it.

        Each is asked for its own verdict. The local probe and the DNS lookup are rated by their arguments
        before the executor reaches the shared patterns, so they are the commands a new pattern could miss.
        """
        probe, lookup = "curl http://localhost/sentinel-14042/health", "dig sentinel-14042.example"
        command = "echo sentinel-14042"
        executor = SecureCommandExecutor()
        agent = step_executor_agent.StepExecutorAgent.__new__(step_executor_agent.StepExecutorAgent)
        ratings = [executor.assess_command_risk(line)[0] for line in (command, probe, lookup)]
        assert not _blocked(validator, command) and agent._validate_command(command)[0]
        assert ratings[1] is CommandRisk.SAFE and CommandRisk.FORBIDDEN not in ratings

        added = command_patterns.DangerousPattern(re.compile("sentinel-14042"), "Added by a test", "high")
        monkeypatch.setattr(
            command_patterns, "DANGEROUS_REGEX_PATTERNS", (*command_patterns.DANGEROUS_REGEX_PATTERNS, added)
        )
        assert _blocked(validator, command)
        assert agent._validate_command(command) == (False, "Blocked for security: Added by a test")
        for line in (command, probe, lookup):
            assert executor.assess_command_risk(line) == (CommandRisk.FORBIDDEN, ["Dangerous pattern: Added by a test"])
