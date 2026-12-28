# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which forms of a program only read, for every surface that asks (#23786).

Two surfaces limit commands to reads: the backend's approval line
(``security.read_only_commands``) and the SLM node execute route. A rule both of
them need is written here once.
"""

import re
from typing import FrozenSet, List, Optional, Tuple

#: Paths with no end, or with reads that have effects.
UNBOUNDED_PATHS: tuple[str, ...] = ("/dev/", "/proc/", "/sys/")

#: The only flags ``tail`` may carry: any other could be a form of ``--follow``, which never returns.
TAIL_FLAGS: re.Pattern[str] = re.compile(r"^(-n\d*|-\d+|--lines(=\d+)?)$")

#: ``ip`` objects and the verbs that only read; ``ip addr add`` / ``ip route del`` write. Options other than
#: these (``-b`` batch, ``-n`` netns, ``-force``) can run or change something, so they are not allowed.
_IP_OBJECTS: FrozenSet[str] = frozenset(
    {"a", "addr", "address", "l", "link", "r", "route", "n", "neigh", "neighbor", "neighbour", "rule", "maddr"}
)
_IP_READ_VERBS: FrozenSet[str] = frozenset({"show", "list", "ls", "lst", "get"})
_IP_FLAGS: FrozenSet[str] = frozenset(
    {"-4", "-6", "-br", "-brief", "-o", "-oneline", "-s", "-stats", "-d", "-details", "-j", "-json", "-p", "-c"}
)


def ip_is_read_only(args: List[str]) -> bool:
    """``ip [read-only options] OBJECT [show|list|...] [dev NAME]``: a bare object means ``show``."""
    rest = [arg for arg in args if arg not in _IP_FLAGS]
    if not rest or rest[0] not in _IP_OBJECTS:
        return False
    return len(rest) == 1 or rest[1] in _IP_READ_VERBS


# ``ps`` lists processes and never their environment (BSD "e"): a line is BSD words or dash options, not both,
# and only the value forms below are accepted.
#: BSD words as written. ``-aux`` is BSD ``aux`` to ps unless a user ``x`` exists, so it counts as BSD.
_PS_BSD_WORD: re.Pattern[str] = re.compile(r"(?:[auxfwl]+|-aux[fwl]*|\d+)\Z")
#: Dash options that take no value: every process, full format, wide. A new letter needs every pairing checked.
_PS_DASH_FLAGS: re.Pattern[str] = re.compile(r"-[AefFw]+\Z")
_PS_FIELD = (
    r"(?:pid|ppid|pgid|sid|tid|user|euser|ruser|uid|euid|gid|group|comm|cmd|args|command|%cpu|%mem|pcpu|pmem"
    r"|cpu|rss|vsz|sz|etime|etimes|time|cputime|stat|state|s|start|lstart|stime|tty|tname|nice|ni|pri|nlwp"
    r"|wchan|psr|c|f|cls|policy|rtprio|unit|slice|cgroup)(?:=[\w %]*)?"
)
_PS_FIELDS: re.Pattern[str] = re.compile(rf"{_PS_FIELD}(?:[, ]{_PS_FIELD})*\Z")
_PS_NUMBERS: re.Pattern[str] = re.compile(r"\d+(?:,\d+)*\Z")
_PS_NAMES: re.Pattern[str] = re.compile(r"\w[\w.-]*(?:,\w[\w.-]*)*\Z")
_PS_SORT: re.Pattern[str] = re.compile(r"[+-]?[%\w]+(?:,[+-]?[%\w]+)*\Z")
_PS_VALUES: dict[str, re.Pattern[str]] = {
    "p": _PS_NUMBERS,
    "C": _PS_NAMES,
    "u": _PS_NAMES,
    "U": _PS_NAMES,
    "o": _PS_FIELDS,
    "--pid": _PS_NUMBERS,
    "--ppid": _PS_NUMBERS,
    "--user": _PS_NAMES,
    "--format": _PS_FIELDS,
    "--sort": _PS_SORT,
}
_PS_LONG_FLAGS: FrozenSet[str] = frozenset({"--no-headers"})
#: A dash cluster ending in an option that takes a value.
_PS_VALUED_CLUSTER: re.Pattern[str] = re.compile(r"-[AefFw]*([pCuUo])(.*)\Z")
#: The valued letters whose value may be written against them; the others take it as their own word.
_PS_ATTACHABLE: FrozenSet[str] = frozenset("p")


def _ps_option(word: str) -> Tuple[str, Optional[str]] | None:
    """The value option *word* ends in and the value written with it, or ``None`` when it takes none."""
    if word.startswith("--"):
        name, equals, value = word.partition("=")
        return (name, value if equals else None) if name in _PS_VALUES else None
    match = _PS_VALUED_CLUSTER.match(word)
    if match is None:
        return None
    return match[1], match[2] or None


def _ps_value_ok(word: str, option: str, attached: Optional[str], following: Optional[str]) -> bool:
    """Whether the value of *option* is one ps may be given, written where it may be written."""
    if attached is not None:
        if not word.startswith("--") and option not in _PS_ATTACHABLE:
            return False
        return bool(_PS_VALUES[option].match(attached))
    return following is not None and not following.startswith("-") and bool(_PS_VALUES[option].match(following))


def _ps_width(word: str, following: Optional[str]) -> int:
    """How many words the dash or long option *word* takes; 0 when it is not allowed."""
    if word in _PS_LONG_FLAGS or _PS_DASH_FLAGS.match(word):
        return 1
    option = _ps_option(word)
    if option is None or not _ps_value_ok(word, option[0], option[1], following):
        return 0
    return 1 if option[1] is not None else 2


def _ps_formats(word: str) -> Tuple[bool, int]:
    """Whether the dash or long option *word* asks for full format, and how many column lists it gives."""
    if word.startswith("--"):
        return False, int(word.partition("=")[0] == "--format")
    option = _ps_option(word)
    letters = word if option is None else word[: word.index(option[0], 1) + 1]
    return "f" in letters or "F" in letters, int(option is not None and option[0] == "o")


def ps_is_read_only(args: List[str]) -> bool:
    """Whether ``ps`` with *args* lists processes without printing any environment."""
    bsd = dash = full = False
    columns = index = 0
    while index < len(args):
        word = args[index]
        if _PS_BSD_WORD.match(word):
            bsd = True
            index += 1
            continue
        width = _ps_width(word, args[index + 1] if index + 1 < len(args) else None)
        if not width:
            return False
        dash = dash or not word.startswith("--")
        full_format, column_lists = _ps_formats(word)
        full, columns = full or full_format, columns + column_lists
        index += width
    return not (bsd and dash) and columns <= 1 and not (full and columns)
