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

The move rule (``mv /* *``) names (#17852):

- moving away the root, a top-level or home directory, a directory directly under ``/opt``, ``/srv``,
  ``/var``, ``/var/lib`` or ``/var/log``, the installation folder or a component, or all the contents of one of these;
- moving into or out of a system tree (``/root`` included), a dot entry of a home directory, or the
  installation's ``.env*``, ``.git`` and data directories, but not a session workspace.

Other moves between absolute paths are not named.
"""

import fnmatch
import posixpath
from os.path import realpath
from typing import List, Set, Tuple

from autobot_shared.paths import INSTALL_COMPONENT_PREFIX
from autobot_shared.ssot_config import config
from security.command_forms import ParsedCommand, ParsedLine

_TEMPORARY_ROOTS = ("/tmp", "/var/tmp")  # nosec B108  # compared with, never written to
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"})
_LONG_FLAGS = {"rm": {"--recursive": "r", "--force": "f"}, "chmod": {"--recursive": "R"}, "chown": {"--recursive": "R"}}
_GLOB_CHARS = "*?["
_MOVE_RULE = "mv /* *"
_SYSTEM_TREES = frozenset("bin boot dev etc lib lib32 lib64 libx32 proc root sbin sys usr".split())
_PARENTS_OF_WHOLE_DIRECTORIES = ("/home", "/opt", "/srv", "/var", "/var/lib", "/var/log")
_BACKEND_COMPONENT = "autobot-backend"
_ENV_TEMPLATES = (".env.example", ".env.sample", ".env.template")
_EVERYTHING_CHARS = frozenset("*?.[]!^{},")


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


def reads_targets(pattern: str) -> bool:
    """A rule whose text alone says too much: it is read against the parsed command's targets."""
    return removes_paths(pattern) or pattern == _MOVE_RULE


def _move_operands(args: Tuple[str, ...]) -> Tuple[List[str], str]:
    """The sources and the destination of an ``mv``, ``-t DIR`` and ``--target-directory`` included."""
    words: List[str] = []
    target = ""
    while args:
        word, args = args[0], args[1:]
        if word == "--":
            words.extend(args)
            break
        if not word.startswith("-") or word == "-":
            words.append(word)
            continue
        if word.startswith("--"):
            option, _, value = word.partition("=")
            names_target = "--target-directory".startswith(option)
        else:
            _, found, value = word[1:].partition("t")
            names_target = bool(found)
        if names_target:
            if not value and args:
                value, args = args[0], args[1:]
            target = value
    if target:
        return words, target
    return (words[:-1], words[-1]) if len(words) > 1 else (words, "")


def _absolute(word: str) -> str:
    """*word* normalised, with ``~`` spelled as a home directory; "" for a relative path."""
    if word.startswith("~"):
        user, _, rest = word[1:].partition("/")
        word = f"/root/{rest}" if user == "root" else f"/home/{user or '~'}/{rest}"
    return "/" + posixpath.normpath(word).lstrip("/") if word.startswith("/") else ""


def _may_be_a_dot_entry(part: str) -> bool:
    return part.lstrip("{").startswith(".") or ",." in part


def _in_system_tree(path: str) -> bool:
    """Inside a system tree, or under a first part that is not spelled out and so may be one."""
    first = path.split("/")[1]
    return first in _SYSTEM_TREES or any(c in first for c in _GLOB_CHARS + "{$`")


def _in_a_home_dot_entry(path: str) -> bool:
    parts = path.split("/")
    return parts[1] == "home" and len(parts) > 3 and _may_be_a_dot_entry(parts[3])


def _within(path: str, folder: str) -> bool:
    """*path* is *folder* or below it; a glob part of either stands for a name it matches."""
    parts, names = path.split("/"), folder.split("/")
    pairs = list(zip(parts, names))
    return len(parts) >= len(names) and all(fnmatch.fnmatchcase(b, a) or fnmatch.fnmatchcase(a, b) for a, b in pairs)


def _installation() -> str:
    """The folder that holds the components, "" when it is not configured as a real folder."""
    base = _absolute(str(config.path.base_dir))
    parent = posixpath.dirname(base)
    if posixpath.basename(base) == _BACKEND_COMPONENT and posixpath.dirname(parent) != "/home":
        base = parent
    return "" if base == "/" else base


def _data_folder() -> str:
    """The configured data directory; "" when it is, or holds, the installation and so says nothing."""
    data = _absolute(str(config.path.data_path))
    base = _absolute(str(config.path.base_dir))
    return "" if not data or _within(base, data) or data == "/" else data


def _is_component(part: str) -> bool:
    return part.startswith(INSTALL_COMPONENT_PREFIX)


def _may_be_kept_entry(part: str) -> bool:
    """``.git`` or ``.env*`` but no template, or a dot entry that is not spelled out and so may be one."""
    if part == ".git" or (part.startswith(".env") and part not in _ENV_TEMPLATES):
        return True
    return _may_be_a_dot_entry(part) and any(c in part for c in _GLOB_CHARS + "{")


def _in_a_workspace(path: str) -> bool:
    """Strictly inside a scratch root that is spelled out, with nothing after it that may lead back out."""
    for root in scratch_roots():
        if path.startswith(root + "/"):
            below = path[len(root) + 1 :]
            hidden = any(part.startswith(".") and any(c in part for c in _GLOB_CHARS) for part in below.split("/"))
            return not hidden and not any(c in below for c in "{$`")
    return False


def _in_the_installation(path: str) -> bool:
    """An ``.env*`` or ``.git`` of the installation, its data directory or a component's, or anything under them."""
    if _in_a_workspace(path):
        return False
    base, data = _installation(), _data_folder()
    if data and _within(path, data):
        return True
    if not base or not _within(path, base):
        return False
    parts = path.split("/")[base.count("/") + 1 :]
    below = parts[1:] if parts and _is_component(parts[0]) else parts
    return bool(below and fnmatch.fnmatchcase("data", below[0])) or any(map(_may_be_kept_entry, parts))


def _kept_from_both_sides(path: str) -> bool:
    """A path nothing is moved out of or into."""
    return _in_system_tree(path) or _in_a_home_dot_entry(path) or _in_the_installation(path)


def _all_of(path: str) -> str:
    """The folder *path* stands for when its last part only means "everything in it"."""
    parent, _, last = path.rpartition("/")
    if last and set(last) <= _EVERYTHING_CHARS and parent not in _TEMPORARY_ROOTS:
        return parent or "/"
    return path


def _takes_a_whole_folder(path: str) -> bool:
    """The root, a top-level or listed folder, a component, or one that is or holds the installation or its data."""
    folder = _all_of(path)
    if (
        folder in scratch_roots()
        or folder.count("/") == 1
        or posixpath.dirname(folder) in _PARENTS_OF_WHOLE_DIRECTORIES
    ):
        return True
    base = _installation()
    if base and posixpath.dirname(folder) == base and _is_component(posixpath.basename(folder)):
        return True
    return any(_within(kept, folder) for kept in (base, _data_folder()) if kept)


def _moves_the_system(args: Tuple[str, ...]) -> bool:
    sources, destination = _move_operands(args)
    moved = [path for path in map(_absolute, sources) if path]
    if not moved:
        return False
    into = _absolute(destination)
    if any(_takes_a_whole_folder(path) or _kept_from_both_sides(path) for path in moved):
        return True
    return bool(into) and _kept_from_both_sides(into)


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
    if pattern == _MOVE_RULE:
        return command.name == "mv" and _moves_the_system(command.args)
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
