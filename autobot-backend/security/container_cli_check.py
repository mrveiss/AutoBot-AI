# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22871: container-escape policy for every container CLI, behind any wrapper or ``sh -c``. Fails CLOSED.

The tables (wrappers, container CLIs, forbidden set) live in ``security.docker_unwrap``; nothing here
keeps a second list. Docker-grammar CLIs (docker, podman, docker-compose, nerdctl) get the escape-flag,
mount and nsenter checks; ctr, crictl and ``kubectl exec`` are forbidden outright; ``sh|bash|dash|zsh -c``
strings are split and re-checked, bounded by ``_MAX_DEPTH``; an opaque runner (``xargs``...) is denied
when a container CLI follows it; ``find -exec|-execdir|-ok|-okdir`` operands are re-checked, and a shell fed by a
pipeline (``echo "docker ..." | sh``) is denied when a container CLI is anywhere upstream (#22929).
"""

import os
import re
import shlex
from typing import FrozenSet, List, Optional, Tuple

from security.command_segments import (
    SUBSTITUTED,
    UNTERMINATED_HEREDOC,
    command_segments,
    piped_segments,
    split_substitutions,
    too_many_expansions,
    unparsed_segment_reasons,
)
from security.docker_exec_check import docker_args, docker_escape_findings, split_or_fallback
from security.docker_unwrap import (
    _MAX_DEPTH,
    CONTAINER_CLIS,
    FORBIDDEN_CLIS,
    FORBIDDEN_KUBECTL_VERBS,
    OPAQUE_WRAPPERS,
    SHELL_BINARIES,
    WRAPPERS,
    command_args,
    container_cli_args,
    find_binary,
    find_exec_operands,
    first_word_in,
    strip_docker_quoting,
    unwrapped_command,
)
from security.network_tool_commands import NETWORK_TOOL_COMMANDS
from security.script_file_check import (
    FISH_CODE_OPTS,
    INTERPRETERS,
    SHELL_VALUE_OPTS,
    STDIN_PATHS,
    option_values,
    program_source,
    quoted_redirect_words,
    read_invocation,
    split_redirections,
)

# Opaque runners whose arguments are joined with spaces and run as a shell string.
_SHELL_STRING_RUNNERS = frozenset({"eval", "watch"})


def _mentions_cli(text: str) -> bool:
    """True when any container CLI appears as a word anywhere in ``text`` (the shared separator-aware split)."""
    return first_word_in(text, CONTAINER_CLIS) is not None


def _sets_c(tok: str, fish: bool) -> bool:
    """True when the option ``tok`` makes the shell run a string (``-c``, in a bundle too; fish ``--command``)."""
    short = tok.startswith("-") and not tok.startswith("--")
    return (short and "c" in tok[1:]) or (fish and tok == "--command")


def _later_code(rest: List[str], fish: bool) -> bool:
    """True when tokens after a stray non-option set ``-c`` or name a container CLI: the line cannot be read."""
    return any(_sets_c(tok, fish) for tok in rest) or find_binary(rest, CONTAINER_CLIS) is not None


def shell_c_parts(tokens: List[str]) -> Optional[Tuple[Optional[str], List[str]]]:
    """``(the -c string, the args after it)`` of a shell command line (tokens start at the shell), or None.

    ``(None, rest)`` means a non-option came before ``-c`` was seen yet ``rest`` still sets ``-c`` or names a
    container CLI (``fish -d 3 -c ...``: an option value we do not know): unlocatable, so the caller denies.

    The string is the first non-option word once ``-c`` is set: option values (one per ``o``/``O`` of a
    bundle, ``--rcfile``...) and a lone ``--`` may sit between. fish also takes ``--command[=]STRING``.
    """
    fish = _is_fish(tokens)
    value_opts = SHELL_VALUE_OPTS | (FISH_CODE_OPTS if fish else frozenset())
    c_seen, i = False, 1
    while i < len(tokens):
        tok = tokens[i]
        if fish and tok.startswith("--command="):
            return tok.partition("=")[2], tokens[i + 1 :]
        if not tok.startswith(("-", "+")) or tok == "-":
            if c_seen:
                return tok, tokens[i + 1 :]
            rest = tokens[i + 1 :]  # a script path, no -c string, unless a later token says otherwise
            return (None, rest) if _later_code(rest, fish) else None
        c_seen = c_seen or _sets_c(tok, fish)
        i += 1 + option_values(tok, value_opts)
    return None


def _is_fish(tokens: List[str]) -> bool:
    return os.path.basename(strip_docker_quoting(tokens[0])) == "fish"


def fish_init_commands(tokens: List[str]) -> List[str]:
    """The code fish runs from ``-C X`` / ``--init-command X`` / ``--init-command=X`` (tokens start at fish)."""
    if not _is_fish(tokens):
        return []
    found = []
    for i, tok in enumerate(tokens[1:], start=1):
        if tok in FISH_CODE_OPTS and i + 1 < len(tokens):
            found.append(tokens[i + 1])
        elif tok.startswith("--init-command="):
            found.append(tok.partition("=")[2])
    return found


def _shell_findings(payload: str, args: List[str], depth: int) -> List[str]:
    """Findings for a ``-c`` string: unparseable + mentions a CLI is denied, else each segment re-checked.

    The args after the string become ``$0 $1 ...``, so one naming a CLI (``sh -c '"$@"' _ docker run ...``)
    runs it where the string cannot show it: denied, whatever the string says (fail closed).
    """
    found = [f"Container CLI in the args of a shell -c string: {args[0]}"] if find_binary(args, CONTAINER_CLIS) else []
    try:
        shlex.split(payload)
    except ValueError:
        if _mentions_cli(payload):
            found.append(f"Unparseable shell -c string mentions a container CLI: {payload!r}")
        return found
    segments = command_segments(payload)
    found.extend(unparsed_segment_reasons(segments))
    found.extend(piped_shell_findings(payload))  # the pipes are lost once the string is split into segments
    for segment in segments:
        if segment != UNTERMINATED_HEREDOC:
            found.extend(container_cli_findings(segment, depth + 1))
    return found


def _enables_replace(arg: str) -> bool:
    """True for an option that makes the runner fill its command from input: -I/-i (also inside a bundle), --replace."""
    if arg.startswith("--"):
        name = arg[2:].partition("=")[0]  # getopt accepts any unique prefix: --rep=% is --replace=%
        return bool(name) and "replace".startswith(name)
    return arg.startswith("-") and any(c in arg[1:] for c in "IiJ")  # -J: BSD xargs' replace string


def _runner_command_unknowable(base: str, args: List[str]) -> bool:
    """True when an opaque runner's command cannot be known. Blunt on purpose: no option parsing (#22871).

    Parsing each runner's options to find "the command word" was bypassed by every option spelling it missed
    (``parallel -j 4 sudo``, ``xargs -l sh``, ``--arg-file f``, ``-0I%``). So ANY argument decides: none that is
    not an option (no command at all), a ``{`` (a replace string), an option enabling replacement, or a wrapper
    or shell word anywhere. A harmless command that happens to name one (``xargs grep env``) is denied too.
    """
    if all(a.startswith("-") for a in args):
        return True
    # parallel with no command in FIRST place runs each input line (``::: …``, ``:::: file``, ``-a file``) as a
    # command; options first (``-j4 gzip``) are denied too rather than parsed.
    if base == "parallel" and (not args[0] or args[0].startswith(("-", ":"))):
        return True
    return any("{" in a or _enables_replace(a) or os.path.basename(a) in WRAPPERS | SHELL_BINARIES for a in args)


def _opaque_findings(base: str, head: List[str], depth: int) -> List[str]:
    """Findings for a runner of an unknowable inner command (``xargs``...): a CLI word anywhere is denied.

    A shell behind it has its ``-c`` string re-checked; for ``eval`` / ``watch`` the arguments ARE a shell string.
    """
    # No command word, a replace string, or a wrapper/shell anywhere: the command is unknowable: deny.
    if _runner_command_unknowable(base, [strip_docker_quoting(t) for t in head[1:]]):
        return [f"{base} runs a command that cannot be known (missing, placeholder, wrapper or shell)"]
    rest, found = head[1:], []
    hit = find_binary(rest, CONTAINER_CLIS)
    if hit:
        found.append(f"Container CLI behind {base}, whose inner command cannot be known: {hit[0]}")
    shell = find_binary(rest, SHELL_BINARIES)
    found.extend(_cli_findings(shell, depth) if shell else [])
    if base in _SHELL_STRING_RUNNERS and rest:
        found.extend(_shell_findings(" ".join(rest), [], depth))
    return found


def _cli_findings(head: List[str], depth: int) -> List[str]:
    """Findings for ``head`` (tokens from the container CLI / shell / opaque runner on)."""
    base = os.path.basename(strip_docker_quoting(head[0]))
    if base in FORBIDDEN_CLIS:
        return [f"Forbidden container runtime CLI: {base}"]
    if base == "kubectl":
        # Only the exec verb is forbidden. Any ``exec`` token fails closed, wherever global flags put it.
        return (
            ["Forbidden: kubectl exec"]
            if FORBIDDEN_KUBECTL_VERBS.intersection(map(strip_docker_quoting, head[1:]))
            else []
        )
    if base in SHELL_BINARIES:
        found = [f for code in fish_init_commands(head) for f in _shell_findings(code, [], depth)]
        parts = shell_c_parts(head)
        if parts is None:
            return found
        if parts[0] is None:
            return found + [f"Shell -c string cannot be located before a non-option word: {head[0]}"]
        return found + _shell_findings(parts[0], parts[1], depth)
    if base in OPAQUE_WRAPPERS:
        return _opaque_findings(base, head, depth)
    return []


_FIND = frozenset({"find"})


def _find_exec_findings(tokens: List[str], depth: int) -> List[str]:
    """Findings for the commands ``find -exec|-execdir|-ok|-okdir`` runs: each operand list is re-checked (#22929)."""
    head = command_args(tokens, _FIND)
    found: List[str] = []
    for operand in find_exec_operands(head) if head else []:
        found.extend(container_cli_findings(shlex.join(operand), depth + 1))
    return found


def _ordered(segment: str) -> Tuple[List[str], bool, FrozenSet[str]]:
    """``(tokens, stdin replaced, quoted redirect words)``, redirections moved behind the other words.

    So no wrapper or option walk meets one; a process substitution is read as one word.
    """
    split = split_substitutions(segment, lambda whole, _inner: SUBSTITUTED if whole[0] in "<>" else whole)
    text = segment if split is None else split[0]
    literal = quoted_redirect_words(text)
    rest, moved, _replaced, _stdin = split_redirections(split_or_fallback(text), literal)
    return rest + moved, _stdin_replaced(segment), literal


def _without_arithmetic(text: str) -> str:
    """``text`` without what stands from the first ``$((`` to the last ``))``: a ``<`` in there compares.

    Hiding too much only refuses more. Plain searches, so the time does not grow with the number of openers.
    """
    start = text.find("$((")
    end = text.rfind("))", start + 3) if start >= 0 else -1
    return text if end < 0 else text[:start] + SUBSTITUTED + text[end + 2 :]


def _stdin_replaced(segment: str) -> bool:
    """True when a redirection of ``segment`` itself, not of a substitution in it, replaces its standard input."""
    split = split_substitutions(segment)
    text = _without_arithmetic(segment if split is None else split[0])
    return split_redirections(split_or_fallback(text), quoted_redirect_words(text))[2]


def _stdin_program(tokens: List[str], literal: FrozenSet[str]) -> Optional[str]:
    """The interpreter in ``tokens`` (behind any wrapper) that takes its program from standard input, or None.

    Whether a redirection replaced that input is the caller's to know: see :func:`_stdin_replaced`.
    """
    head = command_args(tokens, INTERPRETERS)
    if not head:
        return None
    heads = (command_args(tokens, SHELL_BINARIES), head)
    invocations = (read_invocation([strip_docker_quoting(t) for t in h], literal) for h in heads if h)
    reads = any(found.program == "stdin" for found in invocations)
    return os.path.basename(strip_docker_quoting(head[0])) if reads else None


#: What stands for a substitution that downloads: its value is text nobody has read.
_FETCHED = "__downloaded__"
#: Stands in front of a substitution in which a shell or interpreter runs what is piped to the command around it.
_RUNS_INPUT = "__runs_input__"
_PROGRAM_MARKS = frozenset({_FETCHED, _RUNS_INPUT + _FETCHED})
_SOURCES = frozenset({"source", "."})
_INPUT_RUNNERS = frozenset({"xargs", "parallel"})
_VARIABLE_COMMAND = re.compile(r"\$\{?[A-Za-z_]\w*\}?")


def _downloads(text: str) -> bool:
    """True when ``text`` runs a network tool: itself, or in a string or command it hands on to be run."""
    if _FETCHED in text or command_args(_ordered(text)[0], NETWORK_TOOL_COMMANDS) is not None:
        return True
    from security.command_forms import parse_shell_line  # it reads ``-c`` strings with this module's reader

    return any(command.name in NETWORK_TOOL_COMMANDS for command in parse_shell_line(text).commands)


def _runs_its_input(line: str) -> bool:
    """True when a command of ``line``, or of a substitution marked in it, runs what is piped to the whole line."""
    commands = piped_segments(line, lambda _segment: frozenset({"piped"}))  # one behind a pipe has other input
    return any(_RUNS_INPUT in text or _fed_program(text) for text, piped in commands if not piped)


def _marked(command: str, lines: List[str], nested: bool = False) -> str:
    """``command`` with each substitution that downloads replaced by :data:`_FETCHED`; any other stays as written.

    One that runs its input (``| tee >(sh)``) also gets :data:`_RUNS_INPUT` in front. Every substitution is a
    command line of its own: each one's marked text is added to ``lines`` once, here, where it is read. In such a
    ``nested`` text an ordinary substitution becomes one plain word, so none is read again at every level.
    """

    def mark(whole: str, inner: str) -> str:
        masked = _marked(inner, lines, nested=True)
        lines.append(masked)
        downloads = any(_downloads(segment) for segment in command_segments(masked))
        text = _FETCHED if downloads else "_" if nested else whole
        return _RUNS_INPUT + text if _runs_its_input(masked) else text

    split = split_substitutions(command, mark)
    return command if split is None else split[0]


def _words(tokens: List[str]) -> List[str]:
    """The command behind its wrappers, unquoted; empty when there is none to read."""
    return [strip_docker_quoting(t) for t in unwrapped_command(tokens) or []]


def _runs_fetched(segment: str, marks: FrozenSet[str]) -> Optional[str]:
    """The command in ``segment`` that runs one of ``marks`` (downloaded text) as its program (#23300)."""
    tokens, _replaced, literal = _ordered(segment)
    words = _words(tokens)
    if not words:
        return None
    name = os.path.basename(words[0])
    if any(mark in words[0] for mark in marks):
        return "the shell"
    if name == "eval":
        return name if any(mark in word for word in words[1:] for mark in marks) else None
    if name in _SOURCES:
        return name if words[1:2] and words[1] in marks else None
    head = command_args(tokens, INTERPRETERS)
    if not head:
        return None
    parts = shell_c_parts(head) if command_args(tokens, SHELL_BINARIES) else None
    source = (parts[0] if parts else program_source([strip_docker_quoting(t) for t in head], literal)) or ""
    run = [source, *fish_init_commands(head)]
    return os.path.basename(strip_docker_quoting(head[0])) if any(m in code for m in marks for code in run) else None


def _fed_program(segment: str, depth: int = 0) -> Optional[str]:
    """What in ``segment`` runs its piped input: an interpreter (also inside ``-c``), ``source``, ``$SHELL``."""
    tokens, replaced, literal = _ordered(segment)
    if replaced:  # a file or text stands where the pipe was, for whatever runs here
        return None
    words = _words(tokens)
    if words and words[0] in _SOURCES and words[1:2] and words[1] in STDIN_PATHS:
        return words[0]
    if words and _VARIABLE_COMMAND.fullmatch(words[0]):
        return words[0]
    runner = command_args(tokens, OPAQUE_WRAPPERS)
    if runner and os.path.basename(strip_docker_quoting(runner[0])) in _INPUT_RUNNERS:
        behind = find_binary(runner[1:], INTERPRETERS)
        if behind:
            return os.path.basename(behind[0].split()[0])
    shell = command_args(tokens, SHELL_BINARIES)
    parts = shell_c_parts(shell) if shell else None
    if parts and parts[0] and depth < _MAX_DEPTH:  # the string's own commands inherit the pipe
        inner = (_fed_program(text, depth + 1) for text in command_segments(parts[0]))
        return next((program for program in inner if program), None)
    return _stdin_program(tokens, literal)


def _upstream_facts(segment: str) -> FrozenSet:
    """What a command puts into its pipe that matters here: a download, a container CLI word."""
    found = {("download", "")} if _downloads(segment) else set()
    cli = first_word_in(segment, CONTAINER_CLIS)
    return frozenset(found | ({("cli", cli.split()[0])} if cli else set()))


def _read_marks(segment: str) -> FrozenSet[str]:
    """``$name`` and ``${name}`` for each variable a ``read`` in ``segment`` fills."""
    words = _words(split_or_fallback(segment))
    if words[:1] != ["read"]:
        return frozenset()
    names = [word for word in words[1:] if word.isidentifier()] or ["REPLY"]
    return frozenset(mark for name in names for mark in (f"${name}", f"${{{name}}}"))


def piped_shell_findings(command: str) -> List[str]:
    """A shell or interpreter given text from elsewhere runs what nobody inspected.

    Denied when a container CLI is anywhere upstream of a shell (#22929), or a network tool is anywhere
    upstream of a shell or interpreter, or its output is substituted in or ``read`` in as the program
    (#23300). Needs the WHOLE line: the executor judges a chained line segment by segment and calls
    this on the line first.
    """
    if too_many_expansions(command):
        return ["Too many substitutions to read (#23300)"]
    inner_lines: List[str] = []
    line = _marked(command, inner_lines)
    found = [finding for text in (line, *inner_lines) for finding in _fed_shell_findings(text)]
    return list(dict.fromkeys(found))


def _fed_shell_findings(line: str) -> List[str]:
    """:func:`piped_shell_findings` for one marked line, the text inside its substitutions aside."""
    found, marks = [], _PROGRAM_MARKS
    for segment, upstream in piped_segments(line, _upstream_facts):
        downloaded = ("download", "") in upstream
        if downloaded:
            marks |= _read_marks(segment)
        program = _runs_fetched(segment, marks)
        if program:
            found.append(f"A network download is run by {program}, unread (#23300)")
        program = (_fed_program(segment) or ("sh" if _RUNS_INPUT in segment else None)) if upstream else None
        if not program:
            continue
        clis = sorted(name for kind, name in upstream if kind == "cli")
        if clis and program in SHELL_BINARIES:
            found.append(f"Container CLI feeds a shell that reads its program from stdin: {clis[0]}")
        if downloaded:
            found.append(f"A network download feeds {program}, which runs it unread (#23300)")
    return found


def container_cli_findings(command: str, depth: int = 0) -> List[str]:
    """Every container-escape finding for a command line.

    A chained line (``echo docker | xargs ...``) is also judged one segment at a time: the whole-line scan stops
    at the FIRST container CLI / shell / runner word, so ``docker`` named as data in an earlier segment would
    hide a runner in a later one. A single segment is judged too: ``command_segments`` strips the group
    openers (``(docker ...)``, ``{ docker ...; }``) that hide the CLI word from the whole-line scan.
    A segment identical to the line is not judged twice: nested ``find -exec`` operands would double the work
    at every level (2**depth calls).
    """
    found = _line_findings(command, depth) + piped_shell_findings(command)
    for segment in command_segments(command):
        if segment not in (UNTERMINATED_HEREDOC, command):
            found.extend(_line_findings(segment, depth))
    return list(dict.fromkeys(found))


def _line_findings(command: str, depth: int) -> List[str]:
    """Every container-escape finding for one command (no separators; see ``command_segments``).

    Both paths always run: the docker path fails closed on an unknown wrapper flag by scanning every word,
    and that must not hide a ctr / kubectl / ``sh -c`` later in the same command.
    """
    if depth > _MAX_DEPTH:
        return [f"Shell -c nesting deeper than {_MAX_DEPTH}"]
    tokens = split_or_fallback(command)
    docker_tokens = docker_args(tokens)
    found = (
        [f"Docker escape flag: {flag}" for flag in docker_escape_findings(docker_tokens, command)]
        if docker_tokens is not None
        else []
    )
    head = container_cli_args(tokens)
    found.extend(_cli_findings(head, depth) if head else [])
    found.extend(_find_exec_findings(tokens, depth))
    return list(dict.fromkeys(found))
