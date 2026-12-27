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

A part that is not spelled out (a glob, a brace, a variable) counts as any name it may stand for, and links are
followed. At least one source has to be absolute or start with ``~``: ``mv`` with only relative sources is not named.
Other moves are not named.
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
_UNSPELLED_CHARS = "{$`"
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


def _spelled(word: str) -> str:
    """*word* as written, with ``~`` spelled as a home directory; "" for a relative path."""
    if word.startswith("~"):
        user = word[1:].partition("/")[0]
        home = "/root" if user == "root" else f"/home/{user or '~'}"
        word = home + word[1 + len(user) :]
    return word if word.startswith("/") else ""


def _absolute(word: str) -> str:
    """*word* normalised, with ``~`` spelled as a home directory; "" for a relative path."""
    spelled = _spelled(word)
    return "/" + posixpath.normpath(spelled).lstrip("/") if spelled else ""


def _followed(word: str) -> str:
    """Where *word* leads: links are followed before a ``..`` is applied, as the system does it.

    The last part stays as named unless the spelling goes through it (``link/``, ``..``).
    """
    spelled = _spelled(word)
    head, last = posixpath.split(spelled)
    if last in ("", ".", ".."):
        return realpath(spelled)
    return posixpath.join(realpath(head), last)


def _may_be_a_dot_entry(part: str) -> bool:
    return part.lstrip("{").startswith(".") or ",." in part


def _in_system_tree(path: str) -> bool:
    """Inside a system tree, or under a first part that is not spelled out and so may be one."""
    first = path.split("/")[1]
    return first in _SYSTEM_TREES or any(c in first for c in _GLOB_CHARS + "{$`")


def _in_a_home_dot_entry(path: str) -> bool:
    parts = path.split("/")
    if parts[1] != "home" or len(parts) < 4:
        return False
    return _may_be_a_dot_entry(parts[3]) or any(c in parts[3] for c in "$`")


def _unspelled(part: str) -> bool:
    """A brace, a variable or a command in *part*: what it names is not on the line."""
    return any(c in part for c in _UNSPELLED_CHARS)


def _may_name(part: str, name: str) -> bool:
    return _unspelled(part) or fnmatch.fnmatchcase(name, part)


def _within(path: str, folder: str) -> bool:
    """*path* is, or may be, *folder* or below it; a part of either that is not spelled out stands for a name."""
    parts, names = path.split("/"), folder.split("/")
    pairs = list(zip(parts, names))
    return len(parts) >= len(names) and all(_may_name(a, b) or _may_name(b, a) for a, b in pairs)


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
    """A component's folder name, or a part that may stand for one; no component has a dot in its name."""
    first = min((part.index(c) for c in _GLOB_CHARS if c in part), default=-1)
    if _unspelled(part) or first < 0:
        return _unspelled(part) or part.startswith(INSTALL_COMPONENT_PREFIX)
    start, tail = part[:first], part[max(part.rindex(c) for c in _GLOB_CHARS + "]" if c in part) + 1 :]
    return "." not in tail and (
        start.startswith(INSTALL_COMPONENT_PREFIX) or INSTALL_COMPONENT_PREFIX.startswith(start)
    )


def _may_be_kept_entry(part: str) -> bool:
    """``.git`` or ``.env*`` but no template, or a dot entry that is not spelled out and so may be one."""
    if part == ".git" or (part.startswith(".env") and part not in _ENV_TEMPLATES):
        return True
    return _unspelled(part) or (_may_be_a_dot_entry(part) and any(c in part for c in _GLOB_CHARS))


def _in_the_installation(path: str) -> bool:
    """An ``.env*`` or ``.git`` of the installation, its data directory or a component's, or anything under them."""
    base, data = _installation(), _data_folder()
    if data and _within(path, data):
        return True
    if not base or not _within(path, base):
        return False
    parts = path.split("/")[base.count("/") + 1 :]
    below = parts[1:] if parts and _is_component(parts[0]) else parts
    return bool(below and _may_name(below[0], "data")) or any(map(_may_be_kept_entry, parts))


def _passed_over(word: str, path: str, linked: bool) -> bool:
    """Inside a scratch root as ``rm`` reads it, with no hidden glob, which may lead back out."""
    if linked or not _in_scratch(word, path):
        return False
    return not any(part.startswith(".") and any(c in part for c in _GLOB_CHARS) for part in path.split("/"))


def _kept_from_both_sides(word: str, path: str, linked: bool) -> bool:
    """A path nothing is moved out of or into, as written or with its links followed."""
    if ".." not in word.split("/") and _passed_over(word, path, linked):
        return False
    real = _followed(word)
    return any(_in_system_tree(p) or _in_a_home_dot_entry(p) or _in_the_installation(p) for p in {path, real})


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


def _moves_the_system(args: Tuple[str, ...], linked: bool) -> bool:
    sources, destination = _move_operands(args)
    moved = [(word, path) for word, path in ((word, _absolute(word)) for word in sources) if path]
    if not moved:
        return False
    if any(word.startswith(("$", "`")) for word in (*sources, destination)):
        return True
    if any(_takes_a_whole_folder(path) or _kept_from_both_sides(word, path, linked) for word, path in moved):
        return True
    if any(_takes_a_whole_folder(_followed(word)) for word, _path in moved if ".." in word.split("/")):
        return True
    into = _absolute(destination)
    # A move into a link to a folder lands in that folder, so the destination's last part is followed too.
    return bool(into) and _kept_from_both_sides(destination.rstrip("/") + "/", into, linked)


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
        return command.name == "mv" and _moves_the_system(command.args, linked)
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
