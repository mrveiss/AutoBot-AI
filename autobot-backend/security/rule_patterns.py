# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a deny or ask pattern names a parsed command (#23920).

The patterns are read as before; what changes is what they are compared with:

- the command without its directory, wrappers or assignments;
- a pattern with short options (``rm -rf /*``) needs those options, in any order or spelling;
- a pattern that is one bare word (``reboot``) names that command with any arguments;
- ``curl *`` also names a bare ``curl``.

For ``rm``, the root and system rules (``/*``) pass over a target strictly inside a scratch
root: the temporary folders and the session workspaces. Home stays covered wherever it is.
"""

import fnmatch
import posixpath
from os.path import realpath
from typing import List, Set, Tuple

from autobot_shared.ssot_config import config
from security.command_forms import ParsedCommand, ParsedLine

_TEMPORARY_ROOTS = ("/tmp", "/var/tmp")  # nosec B108  # compared with, never written to
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"})
_LONG_FLAGS = {"rm": {"--recursive": "r", "--force": "f"}, "chmod": {"--recursive": "R"}, "chown": {"--recursive": "R"}}
_GLOB_CHARS = "*?["


def scratch_roots() -> Tuple[str, ...]:
    """The folders whose contents the root rules leave alone."""
    workspaces = config.path.workspaces_dir
    return _TEMPORARY_ROOTS + ((str(config.path.resolve(workspaces)),) if workspaces else ())


def _pattern_parts(pattern: str) -> Tuple[str, Set[str], List[str]]:
    name, *rest = pattern.split() or [""]
    options = [word for word in rest if len(word) > 1 and word[0] == "-" and word[1] != "-"]
    return name, {flag for word in options for flag in word[1:]}, [word for word in rest if word not in options]


def removes_paths(pattern: str) -> bool:
    """A rule read only against targets: an ``rm`` with options, such as ``rm -rf /*``."""
    name, flags, operands = _pattern_parts(pattern)
    return name == "rm" and bool(flags) and len(operands) == 1


def _options_and_operands(command: ParsedCommand) -> Tuple[Set[str], List[str]]:
    flags: Set[str] = set()
    operands: List[str] = []
    long_flags = _LONG_FLAGS.get(command.name, {})
    for n, word in enumerate(command.args):
        if word == "--":
            return flags, operands + list(command.args[n + 1 :])
        if word.startswith("--"):
            flags.update(flag for long, flag in long_flags.items() if len(word) > 2 and long.startswith(word))
        elif len(word) > 1 and word.startswith("-"):
            flags.update("r" if flag == "R" and command.name == "rm" else flag for flag in word[1:])
        else:
            operands.append(word)
    return flags, operands


def _leaves_the_folder(target: str) -> bool:
    """A ``..`` part, or a glob with more path behind it: where it ends up is not on the line."""
    parts = target.split("/")
    return ".." in parts or any(c in part for part in parts[:-1] for c in _GLOB_CHARS)


def _in_scratch(target: str, path: str) -> bool:
    """True when *path* (normalised) is strictly inside a scratch root, links followed."""
    for root in scratch_roots():
        if not path.startswith(root + "/"):
            continue
        below = path[len(root) + 1 :]
        first = below.split("/", 1)[0]
        everything = first[0] in _GLOB_CHARS or (first[0] == "." and any(c in first for c in _GLOB_CHARS))
        if everything or "{" in below or "$" in below or "`" in below:
            return False
        # ``rm -rf link/`` acts on what the link names, so a trailing slash follows the last part too.
        real = realpath(path if target.endswith("/") else posixpath.dirname(path))
        return real == realpath(root) or real.startswith(realpath(root) + "/")
    return False


def _target_named(target: str, pattern: str, linked: bool) -> bool:
    """Whether the ``rm`` target falls under the rule's target pattern."""
    if target.startswith("/"):
        path = "/" + posixpath.normpath(target).lstrip("/")
        if pattern == "/*":  # a line that makes links may point a scratch path anywhere
            return linked or _leaves_the_folder(target) or not _in_scratch(target, path)
        return fnmatch.fnmatchcase(path, pattern)
    if pattern == ".*":
        if target.startswith("~"):
            return False
        plain = posixpath.normpath(target)
        # ``./*`` is everything here: the ``./`` in front must be seen before it is normalised away.
        # ``./*.log`` or ``./build*`` names some of it, so only bare wildcards or a brace count.
        everything = target.startswith("./") and (set(plain) <= set("*?/") or plain.startswith("{"))
        return everything or plain.startswith(".")
    if pattern == "~":
        return target.startswith("~") and posixpath.normpath(target) == "~"
    return fnmatch.fnmatchcase(target, pattern)


def _without_git_options(args: Tuple[str, ...]) -> Tuple[str, ...]:
    n = 0
    while n < len(args) and args[n].startswith("-"):
        n += 2 if args[n] in _GIT_VALUE_OPTIONS else 1
    return args[n:]


def _texts(command: ParsedCommand) -> List[str]:
    """The strings a pattern without options is compared with."""
    args = _without_git_options(command.args) if command.name == "git" else command.args
    names = [command.name, command.path]
    if command.name.startswith("mkfs."):
        names.append("mkfs")
    lines = [" ".join((name, *args)) for name in names]
    # The trailing space lets ``curl *`` name a bare ``curl``.
    return lines + [line + " " for line in lines] + [f"> {target}" for target in command.writes]


def _names(pattern: str, command: ParsedCommand, linked: bool) -> bool:
    name, flags, operands = _pattern_parts(pattern)
    if " " not in pattern and not any(c in pattern for c in _GLOB_CHARS):
        return command.name == pattern
    if not flags:
        return any(fnmatch.fnmatchcase(text, pattern) for text in _texts(command))
    given, targets = _options_and_operands(command)
    if command.name != name or not flags <= given:
        return False
    if removes_paths(pattern):
        return any(_target_named(target, operands[0], linked) for target in targets)
    return fnmatch.fnmatchcase(" ".join(targets), " ".join(operands))


def pattern_names_a_command(pattern: str, parsed: ParsedLine) -> bool:
    linked = any(command.name == "ln" for command in parsed.commands)
    return any(_names(pattern, command, linked) for command in parsed.commands)


def unreadable_target(parsed: ParsedLine) -> bool:
    """A recursive ``rm`` whose target is a variable: what it removes is not on the line."""
    for command in parsed.commands:
        flags, targets = _options_and_operands(command)
        if command.name == "rm" and "r" in flags and any(t.startswith(("$", "`")) for t in targets):
            return True
    return False
