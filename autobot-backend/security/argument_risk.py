# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Argument-aware command risk (#7384): attack vectors the base-command lookup misses.

Moved out of ``secure_command_executor`` (file-size ceiling, #22614). The executor imports
:func:`argument_aware_risk` as ``_check_argument_aware_risk`` and :data:`DANGEROUS_ENV_VARS` as
``_DANGEROUS_ENV_VARS``; behaviour is unchanged, the rules run in the same order.
"""

from typing import List, Optional, Sequence, Tuple

from autobot_shared.status_enums import CommandRisk
from security.command_patterns import check_dangerous_patterns
from security.command_segments import command_segments
from security.container_cli_check import container_cli_findings
from security.docker_exec_check import split_or_fallback
from security.network_tool_commands import is_local_health_probe
from security.script_file_check import script_file_findings

Risk = Optional[Tuple[CommandRisk, List[str]]]

#: Env vars whose value shadows the linker, the interpreter or the shell (#7375, #7406). Shared by the prefix
#: form (``PATH=/x ls``, in the executor) and the ``export`` form below.
DANGEROUS_ENV_VARS = frozenset(
    {
        # Linker / loader hijack
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        # Path / executable resolution
        "PATH",
        # Shell parsing / startup
        "IFS",
        "BASH_ENV",
        "ENV",
        "PROMPT_COMMAND",
        # #7406: SHELL controls which interpreter `sudo -E` (and other env-
        # preserving wrappers) invoke — `SHELL=/bin/sh; sudo -E sh` is a
        # real escalation chain.
        "SHELL",
        # Interpreter library paths
        "PYTHONPATH",
        "PERL5LIB",
        "RUBYLIB",
        "NODE_PATH",
        "GEM_PATH",
        # Process tracing
        "LD_DEBUG",
    }
)


# #7384: argument-aware risk for tools whose base command is allowlisted
# but whose flags / arguments elevate them to attack vectors.
# Same family as #7375 (env-var prefix) — the base command (`docker`,
# `find`, `dig`) lookup says SAFE/MODERATE, but specific argument shapes
# turn them into container-escape, SUID-recon, or DNS-tunneling vectors.
# `find` argument shapes that signal SUID / setgid recon — used to locate
# privilege-escalation primitives. The wrapped `find` itself is benign
# (allowlisted MODERATE); these argument shapes elevate to HIGH.
_FIND_SUID_RECON_PATTERNS = (
    "-perm -4000",  # setuid bit (-4000)
    "-perm -2000",  # setgid bit (-2000)
    "-perm -u+s",  # setuid (symbolic)
    "-perm -g+s",  # setgid (symbolic)
    "-perm /4000",
    "-perm /2000",
)
# DNS-recon / DNS-tunneling vectors. Real attacker techniques for
# infiltration channels and external host enumeration. Worth at least
# MODERATE so they're audit-logged.
_DNS_RECON_COMMANDS = frozenset({"dig", "nslookup", "host", "whois", "drill"})


def argument_aware_risk(command: str) -> Risk:
    """#7384: detect attack vectors that base-command lookup misses.

    Returns ``(risk, reasons)`` for argument-shape-elevated commands, or ``None`` if no rule fires. The caller
    short-circuits risk assessment so the more-specific reason wins over base-command classification.
    """
    # Tokenise once: flag checks use the string, first-token (DNS) detection the token list.
    tokens = split_or_fallback(command)  # malformed quoting still gets the risk checks
    if not tokens:
        return None
    risk = _wrapper_and_script_risk(command, tokens) or _recon_risk(command, tokens) or _export_risk(tokens)
    if risk is None or risk[0] is CommandRisk.FORBIDDEN:
        return risk
    # #14042: this verdict ends the assessment, so the shared blocking patterns are asked here; without that, a
    # pattern added to them would miss every command rated below (a local probe is SAFE, recon can be approved).
    if dangerous := check_dangerous_patterns(command):
        return (CommandRisk.FORBIDDEN, [f"Dangerous pattern: {match[0]}" for match in dangerous])
    return risk


def _wrapper_and_script_risk(command: str, tokens: Sequence[str]) -> Risk:
    """1. Container escape flags, interpreted script files, and the loopback health-probe exemption."""
    # #22871: docker run --privileged and friends, also nerdctl, ctr/crictl/kubectl exec, wrappers, sh -c and xargs.
    container_findings = container_cli_findings(command)
    if container_findings:
        return (CommandRisk.FORBIDDEN, container_findings)
    separators = len(command_segments(command)) > 1  # else every ``|`` / ``;`` token is a quoted file name
    # An interpreter running an uninspected file (#22929, #23123).
    if script_findings := script_file_findings(tokens, separators, command):
        return (CommandRisk.HIGH, script_findings)
    if is_local_health_probe(tokens):  # #22845: a loopback probe keeps SAFE; other network tools are MODERATE
        return (CommandRisk.SAFE, ["Local health probe (loopback URL, read-only options)"])
    return None


def _recon_risk(command: str, tokens: Sequence[str]) -> Risk:
    """2. ``find`` SUID / setgid recon; 3. DNS recon by first token (no env-var prefix has reached here)."""
    if tokens[0] == "find":
        for pattern in _FIND_SUID_RECON_PATTERNS:
            if pattern in command:
                return (CommandRisk.HIGH, [f"SUID/setgid recon: {pattern}"])
    if tokens[0] in _DNS_RECON_COMMANDS:
        return (CommandRisk.MODERATE, [f"DNS-recon command: {tokens[0]} (audit-logged)"])
    return None


def _export_risk(tokens: Sequence[str]) -> Risk:
    """4. #7406: the ``export VAR=value`` builtin form of the #7375 prefix check, same dangerous-var list.

    ``export PATH=/x; ls`` persists the var in the current shell, so every later command runs with the
    attacker-controlled PATH.
    """
    if tokens[0] != "export":
        return None
    for token in tokens[1:]:
        if "=" not in token:
            continue
        # Strip trailing shell separators (`;`, `&`, `&&`, etc.) that shlex.split keeps glued to the value.
        var, value = token.split("=", 1)
        if var in DANGEROUS_ENV_VARS:
            return (CommandRisk.FORBIDDEN, [f"export of dangerous env-var: {var}={value.rstrip(';&|')!r}"])
    return None
