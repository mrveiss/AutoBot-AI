# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The programs the node execute route runs, and what each may be asked (#23786).

The route promises read-only diagnostics. Every program here has a rule naming
its options and, where it has them, its subcommands. A word without a rule is
refused, and so is a program without a rule. Long options are matched in full.

A separate word is taken as an option's value only when the program always takes
it (and it does not start like an option), or, for an optional value, when the
word has that value's exact form. Any other word is judged on its own.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from autobot_shared.read_only_programs import TAIL_FLAGS, ip_is_read_only, ps_is_read_only


class NodeCommandRefused(ValueError):
    """The command holds something its program's rule does not allow."""


def _any_operands(operands: list[str]) -> bool:
    return True


def _no_operands(operands: list[str]) -> bool:
    return not operands


@dataclass(frozen=True)
class ProgramRule:
    """What one program may be asked. Letters are short options; names are long ones."""

    flags: str = ""  # letters that take no value
    valued: str = ""  # letters that always take a value: the rest of the word, else the next word
    attached: str = ""  # letters whose value, if any, is read here only when written against them
    optional: Mapping[str, re.Pattern[str]] = field(default_factory=dict)  # letter or name -> its value's form
    long_flags: frozenset[str] = frozenset()
    long_valued: frozenset[str] = frozenset()
    words: re.Pattern[str] | None = None  # whole words accepted as written
    value_words: frozenset[str] = frozenset()  # whole words that take the next word
    limits: Mapping[str, Callable[[str], bool]] = field(default_factory=dict)  # letter -> allowed values
    value_prefixes: str = "-"  # a separate value may not start with one of these
    minus_values: Mapping[str, re.Pattern[str]] = field(default_factory=dict)  # ... except in this form
    first: re.Pattern[str] | None = None  # the form of the first word, when it matters
    operands: Callable[[list[str]], bool] = _any_operands
    required: frozenset[str] = frozenset()  # when set, one of these letters or names must be given


#: How many words an option takes (0: refused) and the letters or names it gave.
_Read = tuple[int, tuple[str, ...]]
_REFUSED: _Read = (0, ())


def _word_set(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _in_limits(rule: ProgramRule, name: str, value: str) -> bool:
    check = rule.limits.get(name)
    return check is None or check(value)


def _separate_value(rule: ProgramRule, name: str, following: str | None) -> int:
    """2 when *following* may be the value of *name*, else 0."""
    if following is None:
        return 0
    if following.startswith(tuple(rule.value_prefixes)):
        form = rule.minus_values.get(name)
        if form is None or not form.match(following):
            return 0
    return 2 if _in_limits(rule, name, following) else 0


def _optional_value(rule: ProgramRule, name: str, attached: str, following: str | None) -> int:
    """The words an option with an optional value takes; 0 when the written value has another form."""
    form = rule.optional[name]
    if attached:
        return 1 if form.match(attached) else 0
    return 2 if following is not None and form.match(following) else 1


def _long_option(rule: ProgramRule, word: str, following: str | None) -> _Read:
    name, equals, value = word.partition("=")
    if name in rule.optional:
        width = 0 if equals and not value else _optional_value(rule, name, value, following)
    elif not equals and name in rule.long_flags:
        width = 1
    elif name in rule.long_valued:
        width = 1 if equals else _separate_value(rule, name, following)
    else:
        width = 0
    return width, (name,) if width else ()


def _valued_letter(rule: ProgramRule, letter: str, rest: str, following: str | None) -> int | None:
    """The words taken by a letter that ends its cluster, or ``None`` when *letter* takes no value."""
    if letter in rule.valued:
        if not rest:
            return _separate_value(rule, letter, following)
        return 1 if _in_limits(rule, letter, rest) else 0
    if letter in rule.optional:
        return _optional_value(rule, letter, rest, following)
    if letter in rule.attached:
        return 0 if rest.startswith(("-", "+")) else 1
    return None


def _short_options(rule: ProgramRule, word: str, following: str | None) -> _Read:
    """Read the cluster *word*; refused when any letter has no rule."""
    letters: list[str] = []
    for index, letter in enumerate(word[1:], start=1):
        letters.append(letter)
        width = _valued_letter(rule, letter, word[index + 1 :], following)
        if width is not None:
            return width, tuple(letters)
        if letter not in rule.flags:
            return _REFUSED
    return (1, tuple(letters)) if letters else _REFUSED


def _read_rule_option(rule: ProgramRule, word: str, following: str | None) -> _Read:
    """How *rule* reads the option *word*; refused when it does not allow it."""
    if word in rule.value_words:  # before ``words``: "-n" alone takes the next word
        return _separate_value(rule, word, following), (word,)
    if rule.words is not None and rule.words.match(word):
        return 1, (word,)
    if not word.startswith("-"):
        return _REFUSED
    reader = _long_option if word.startswith("--") else _short_options
    return reader(rule, word, following)


def _operand_positions(executable: str, rule: ProgramRule, args: list[str]) -> list[int]:
    """The positions in *args* of the operands, after every other word passed *rule*."""
    operands: list[int] = []
    given: set[str] = set()
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            operands.extend(range(index + 1, len(args)))
            break
        width, names = _read_rule_option(rule, word, args[index + 1] if index + 1 < len(args) else None)
        if not width and word.startswith("-"):
            raise NodeCommandRefused(f"{executable!r} option {word!r} is not permitted as written")
        if not width:
            operands.append(index)
        given.update(names)
        index += width or 1
    if rule.required and not rule.required & given:
        raise NodeCommandRefused(f"{executable!r} needs one of {sorted(rule.required)}")
    return operands


# Operand rules --------------------------------------------------------------

_SYSTEMCTL_VERBS = _word_set(
    "status is-active is-enabled is-failed list-units list-unit-files list-timers list-sockets list-dependencies"
)
_SERVICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9@_.-]*\Z")
_PACKAGE_NAME = re.compile(r"[^/:]+\Z")


def _systemctl_operands(operands: list[str]) -> bool:
    return not operands or operands[0] in _SYSTEMCTL_VERBS


def _service_is_read_only(args: list[str]) -> bool:
    """``--status-all`` alone, or ``NAME status`` with no other word."""
    return args == ["--status-all"] or (len(args) == 2 and bool(_SERVICE_NAME.match(args[0])) and args[1] == "status")


def _package_operands(operands: list[str]) -> bool:
    """Package names and name patterns, never a file or an address."""
    return all(_PACKAGE_NAME.match(operand) for operand in operands)


def _no_plus_words(operands: list[str]) -> bool:
    """``lsof`` also reads options that start with ``+``."""
    return not any(operand.startswith("+") for operand in operands)


def _one_operand(operands: list[str]) -> bool:
    return len(operands) == 1


def _whole_number(low: int, high: int) -> Callable[[str], bool]:
    return lambda value: value.isascii() and value.isdigit() and low <= int(value) <= high


def _ping_seconds(low: float, high: float) -> Callable[[str], bool]:
    return lambda value: bool(_DECIMAL.match(value)) and low <= float(value) <= high


# ``ping`` must end by itself and may not flood: bounds on count, spacing, waits and size.
_DECIMAL = re.compile(r"\d{1,4}(?:\.\d{1,3})?\Z")
_PING_LIMITS = {
    "c": _whole_number(1, 100),
    "i": _ping_seconds(0.2, 60),
    "w": _whole_number(1, 60),
    "W": _ping_seconds(0, 60),
    "s": _whole_number(0, 65507),
}
# journalctl's optional values, in the exact forms it takes from the next word.
_LINE_COUNT = re.compile(r"(?:\d+|all)\Z")
_BOOT = re.compile(r"(?:all|[+-]?\d+|[0-9a-f]{32}(?:[+-]\d+)?)\Z")


# The rules -------------------------------------------------------------------

#: "-1h", "-2 days": a time before now. The option always takes a value, so this is never read as an option.
_TIME_AGO = re.compile(r"-\d{1,6} ?[a-z]{1,8}\Z")
_SIZE_BELOW = re.compile(r"-\d{1,9}[KMGT]?B?\Z")
_JOURNAL_VALUED = _word_set("--unit --since --until --priority --output --identifier --grep")

PROGRAM_RULES: dict[str, ProgramRule] = {
    # Service / status inspection
    "systemctl": ProgramRule(
        flags="al",
        valued="tn",
        long_flags=_word_set("--no-pager --all --failed --full --no-legend --plain"),
        long_valued=_word_set("--type --state --lines"),
        operands=_systemctl_operands,
    ),
    "journalctl": ProgramRule(
        flags="aekmqrx",
        valued="upStUgo",
        optional={"n": _LINE_COUNT, "--lines": _LINE_COUNT, "b": _BOOT, "--boot": _BOOT},
        long_flags=_word_set(
            "--no-pager --reverse --dmesg --list-boots --disk-usage --quiet --utc --catalog "
            "--no-hostname --pager-end"
        ),
        long_valued=_JOURNAL_VALUED,
        minus_values=dict.fromkeys(("S", "U", "--since", "--until"), _TIME_AGO),
        operands=_no_operands,
    ),
    "service": ProgramRule(),  # judged whole, see _WHOLE_LINE
    # Network diagnostics
    "ping": ProgramRule(
        flags="46anqvDO",
        valued="cWwisIt",
        limits=_PING_LIMITS,
        operands=_one_operand,
        required=frozenset({"c"}),
    ),
    "ss": ProgramRule(
        flags="tulnpaemoisrx460wSOHhbZzd",  # pragma: allowlist secret
        valued="f",
        long_flags=_word_set(
            "--tcp --udp --listening --numeric --processes --all --summary --extended --memory --options "
            "--info --no-header --resolve --ipv4 --ipv6 --unix"
        ),
        long_valued=_word_set("--family"),
    ),
    "netstat": ProgramRule(
        flags="tulnparisegvWT46xwo",
        long_flags=_word_set(
            "--tcp --udp --listening --numeric --programs --all --route --interfaces --statistics --extend"
        ),
        operands=_no_operands,
    ),
    "ip": ProgramRule(),  # judged whole by the shared rule
    # Process inspection
    "ps": ProgramRule(),  # judged whole by the shared rule
    "top": ProgramRule(flags="bcHi1", valued="ndpuo", optional={"w": re.compile(r"\d+\Z")}, operands=_no_operands),
    "uptime": ProgramRule(flags="ps", long_flags=_word_set("--pretty --since"), operands=_no_operands),
    "free": ProgramRule(
        flags="bkmghtwl",
        long_flags=_word_set("--human --bytes --kibi --mebi --gibi --si --total --wide"),
        operands=_no_operands,
    ),
    "df": ProgramRule(
        flags="ahHiklPTv",
        valued="txB",
        long_flags=_word_set("--total --human-readable --inodes --print-type --all --local --portability"),
        long_valued=_word_set("--type --exclude-type --block-size"),
    ),
    "du": ProgramRule(
        flags="abchHkLmsSx0",
        valued="dtB",
        long_flags=_word_set("--summarize --human-readable --all --total --apparent-size --one-file-system --time"),
        long_valued=_word_set("--max-depth --exclude --threshold --block-size"),
        minus_values=dict.fromkeys(("t", "--threshold"), _SIZE_BELOW),
    ),
    "lsof": ProgramRule(flags="nPltVUb", valued="pucd", attached="is", value_prefixes="-+", operands=_no_plus_words),
    # File inspection
    "ls": ProgramRule(
        flags="1aAbBcCdFgGhHiklLmnopqQrRsStuUvxXZf",  # pragma: allowlist secret
        valued="IwT",
        long_flags=_word_set(
            "--all --almost-all --human-readable --recursive --color --full-time --group-directories-first "
            "--directory --inode --size --classify --reverse"
        ),
        long_valued=_word_set("--sort --time --time-style --color"),
    ),
    "cat": ProgramRule(
        flags="AbeEnstTuv",
        long_flags=_word_set(
            "--number --show-all --show-ends --number-nonblank --squeeze-blank --show-tabs --show-nonprinting"
        ),
    ),
    "head": ProgramRule(
        flags="qvz",
        valued="nc",
        long_flags=_word_set("--quiet --verbose"),
        long_valued=_word_set("--lines --bytes"),
        words=re.compile(r"-\d+\Z"),
    ),
    "tail": ProgramRule(words=TAIL_FLAGS, value_words=_word_set("-n --lines")),
    "stat": ProgramRule(
        flags="Lft",
        valued="c",
        long_flags=_word_set("--dereference --file-system --terse"),
        long_valued=_word_set("--format --printf"),
    ),
    "file": ProgramRule(flags="biNhk0", long_flags=_word_set("--brief --mime --mime-type --mime-encoding")),
    # Package queries
    "dpkg": ProgramRule(
        flags="lsL",
        long_flags=_word_set("--list --status --listfiles"),
        operands=_package_operands,
        required=_word_set("l s L --list --status --listfiles"),
    ),
    "rpm": ProgramRule(
        flags="qail",
        long_flags=_word_set("--query --all --info --list"),
        operands=_package_operands,
        required=_word_set("q --query"),
        first=re.compile(r"-[ail]*q[qail]*\Z|--query\Z"),  # the mode comes first
    ),
    # AutoBot helpers
    "autobot-status": ProgramRule(operands=_no_operands),
    "autobot-health": ProgramRule(operands=_no_operands),
}


#: Programs whose whole line one predicate judges, with what it permits.
_WHOLE_LINE: dict[str, tuple[Callable[[list[str]], bool], str]] = {
    "ip": (ip_is_read_only, "show addresses, links, routes, neighbours and rules"),
    "ps": (ps_is_read_only, "list processes without their environment, as BSD words or dash options, not both"),
    "service": (_service_is_read_only, "give one service's status, or --status-all alone"),
}


def check_program(executable: str, args: list[str]) -> list[int]:
    """Return the positions in *args* of the operands, or raise :class:`NodeCommandRefused`."""
    rule = PROGRAM_RULES.get(executable)
    if rule is None:
        raise NodeCommandRefused(f"executable {executable!r} is not permitted")
    if executable in _WHOLE_LINE:
        allowed, permits = _WHOLE_LINE[executable]
        if not allowed(args):
            raise NodeCommandRefused(f"{executable!r} is only permitted to {permits}")
        return []
    if rule.first is not None and not (args and rule.first.match(args[0])):
        raise NodeCommandRefused(f"{executable!r} must start with its query option")
    positions = _operand_positions(executable, rule, args)
    if not rule.operands([args[position] for position in positions]):
        raise NodeCommandRefused(f"{executable!r} arguments are not permitted")
    return positions
