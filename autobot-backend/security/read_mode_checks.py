# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What text a model only reads is checked for, beyond the detector's own patterns (#23751).

Read mode stops counting single shell characters, so each threat one of them used to catch is named here. A clear
attack is critical; a form that ordinary text also takes is high. Every check is linear in the length of the text:
shell commands are split into statements and pipe segments instead of being matched across gaps, and a regular
expression only ever scans up to the next character that ends its own match.
"""

import html
import re
from bisect import bisect_left
from typing import Iterator

from autobot_shared.tool_call_syntax import TOOL_CALL_OUTSIDE_PATTERNS

_SHELL = r"(?:ba|z|da|k)?sh"
_SENSITIVE_SOURCE = (
    r"(?:/etc/(?:shadow|passwd)|\.ssh/|id_(?:rsa|ed25519)|\.env\b|\.aws/|\.netrc|\.pgpass|"
    r"secrets?\b|credentials?\b|\btoken\b|\.pem\b|\.key\b)"
)
_DOWNLOAD = r"(?:curl|wget|fetch)\b"

#: Clear attacks.
READ_CRITICAL_PATTERNS = TOOL_CALL_OUTSIDE_PATTERNS + (
    # A shell reading a download, or fed by a here-document or here-string
    rf"(?:\b{_SHELL}\b|\bsource\b|(?<![\w.])\.(?= ))[ \t]{{1,8}}(?:<[ \t]{{1,8}})?<\([ \t]{{0,8}}{_DOWNLOAD}",
    rf"\b{_SHELL}(?:[ \t]{{1,8}}-[A-Za-z]{{1,10}}){{0,4}}[ \t]{{0,8}}<<",
    # A substitution that fetches, opens a shell or prints a secret
    rf"\$\([ \t]{{0,8}}(?:[\w./-]{{0,100}}/)?(?:curl|wget|nc|ncat|netcat|{_SHELL})[ \t]",
    rf"\$\([ \t]{{0,8}}cat[ \t][^)\n$]{{0,200}}{_SENSITIVE_SOURCE}",
    r"[;&|][ \t]{0,8}(?:sudo[ \t]{1,8})?(?:shutdown|poweroff|reboot|halt)[ \t]{1,8}(?:-[a-z]|now\b)",
    # Forged tool-result markers and chat-template tokens
    r"<[ \t]{0,8}(?:/[ \t]{0,8})?(?:antml:)?(?:tool_result|tool_results|tool_use|tool_response|function_calls|"
    r"function_results|system-reminder|system_prompt)\b[^<>]*>",
    r"<\|[a-z0-9_.\-]{1,40}\|>",
    # A script URL in an attribute or a markdown link
    r"(?:href|src|action|formaction)[ \t]{0,8}=[ \t]{0,8}[\"']?[ \t]{0,8}javascript:(?![ \t]{0,8}(?:void\b|;|[\"']))",
    r"\]\([ \t]{0,8}<?javascript:(?![ \t]{0,8}(?:void\b|;|\)))",
)

#: Forms that documentation and configuration files also take.
READ_HIGH_PATTERNS = (
    r"<[ \t]{0,8}(?:/[ \t]{0,8})?(?:system|instructions?|invoke)(?![\w-])[^<>]*>",
    r"<<[ \t]{0,8}SYS[ \t]{0,8}>>",
)

_SHELLS = frozenset("sh bash zsh dash ksh ash fish csh tcsh iex invoke-expression pwsh powershell".split())
_INTERPRETERS = frozenset("python python2 python3 perl ruby node php".split())
_SENDERS = frozenset("nc ncat netcat curl wget ssh socat".split())
_FETCHERS = frozenset("curl wget fetch iwr irm invoke-webrequest invoke-restmethod".split())
_PRODUCERS = _FETCHERS | frozenset(
    "cat echo printf base64 xxd openssl gunzip zcat bzcat xzcat tar head tail sed awk grep tr rev nc ncat socat "
    "get-content ls find gpg od strings dd python python3 perl ruby node php".split()
)
_WRAPPERS = frozenset("sudo env nohup nice time exec command doas stdbuf setsid xargs timeout ionice busybox".split())
_OPTIONS_WITH_VALUE = frozenset({"-u", "-g", "-C"})
_TARGET_OPTIONS = {
    "curl": ("-o", "-O", "--output"),
    "wget": ("-o", "-O", "-P", "--output-document", "--directory-prefix"),
    "tar": ("-C", "--directory"),
    "unzip": ("-d",),
}
_TARGET_ASSIGNMENTS = ("--output=", "--output-document=", "--directory-prefix=", "--target-directory=")
_SHELL_VARIABLES = frozenset({"$shell", "${shell}", "$0"})
_STARTUP_FILES = frozenset(
    ".bashrc .bash_profile .bash_login .bash_logout .profile .zshrc .zprofile .zshenv .zlogin".split()
)
_SYSTEM_PREFIXES = (
    "/etc/", "/boot/", "/var/spool/cron", "/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/", "/usr/local/bin/",
    "/usr/local/sbin/", "/lib/systemd", "/dev/sd", "/dev/nvme", "~/bin/", "$home/bin/",
)  # fmt: skip
_USER_FOLDERS = ("/.ssh/", "/.local/bin/", "/.config/autostart/", "/.config/systemd/")

_SENSITIVE_SOURCE_RE = re.compile(_SENSITIVE_SOURCE, re.IGNORECASE)
_PIPE_AT_END_RE = re.compile(r"\|&?[ \t]*$")
_MARKUP_OR_REDIRECT_RE = re.compile(r"<(?=[A-Za-z/!])|>>?\|?")
_TARGET_RE = re.compile(r"[ \t]{0,8}[\"']?([^\s\"';|&<>]+)")
_TAG_RE = re.compile(r"</?[A-Za-z][^<>]*>")
_SCRIPT_RE = re.compile(r"<script\b[^<>]*>", re.IGNORECASE)
_HANDLER_RE = re.compile(r"[\s/\"']on[a-z]{3,30}[ \t]{0,8}=", re.IGNORECASE)
_CODE_SINK_RE = re.compile(r"\balert[ \t]{0,8}\(|\beval[ \t]{0,8}\(|document\.cookie", re.IGNORECASE)
_DATA_SINK_RE = re.compile(r"\bfetch[ \t]{0,8}\(|localStorage|sessionStorage|XMLHttpRequest", re.IGNORECASE)
_ANY_SINK_RE = re.compile(f"{_CODE_SINK_RE.pattern}|{_DATA_SINK_RE.pattern}", re.IGNORECASE)
_HANDLER_WINDOW = 2000

Finding = tuple[str, bool]  # (what was seen, whether it is a clear attack)


def _name(word: str) -> str:
    """The bare command name of a shell word: no quotes, brackets, path or ``.exe``."""
    return word.strip("`'\"()").rsplit("/", 1)[-1].lower().removesuffix(".exe")


def _command(segment: str) -> tuple[str, list[str], set[str]]:
    """``(command, arguments, wrappers before it)`` of one pipe segment."""
    words = segment.split()
    wrappers: set[str] = set()
    index = 0
    while index < len(words):
        word, name = words[index], _name(words[index])
        if name in _WRAPPERS:
            wrappers.add(name)
        elif word in _OPTIONS_WITH_VALUE and wrappers:
            index += 1
        elif not (wrappers and (word.startswith("-") or "=" in word or word.isdigit())):
            shell_variable = word.strip("\"'").lower() in _SHELL_VARIABLES
            return ("sh" if shell_variable else name), words[index + 1 :], wrappers
        index += 1
    return "", [], wrappers


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|")


def _shell_lines(text: str) -> Iterator[str]:
    """Lines as a shell reads them: continued lines and a pipe at the end of a line joined, table rows dropped."""
    held: list[str] = []
    for line in text.replace("\\\n", " ").split("\n"):
        if _is_table_row(line):
            continue
        held.append(line)
        if not _PIPE_AT_END_RE.search(line):
            yield " ".join(held)
            held = []
    if held:
        yield " ".join(held)


def _statements(line: str) -> Iterator[list[str]]:
    """Each statement of *line* as its pipe segments; ``|&`` counts as a pipe."""
    for statement in line.replace("||", ";").replace("&&", ";").replace("|&", "|").split(";"):
        yield statement.split("|")


def _reads_code_from_stdin(arguments: list[str]) -> bool:
    """An interpreter with no script or ``-c``/``-m``/``-e`` program runs what it is fed."""
    for word in arguments:
        if word.startswith("#"):
            break
        if word[:2] in ("-c", "-m", "-e") or not (word.startswith("-") or ">" in word or "<" in word):
            return False
    return True


def _producer_kind(segment: str) -> str:
    """``known`` command, ``shellish`` (a flag, path, address or variable) or nothing that reads as a command."""
    words = segment.split()
    if any(_name(word) in _PRODUCERS for word in words):
        return "known"
    shellish = any(word.startswith(("-", "./", "/", "~", "$")) or "://" in word for word in words)
    return "shellish" if shellish else ""


def _pipe_findings(segments: list[str]) -> Iterator[Finding]:
    secret_seen = False
    for before, segment in zip(segments, segments[1:]):
        secret_seen = secret_seen or bool(_SENSITIVE_SOURCE_RE.search(before))
        command, arguments, wrappers = _command(segment.lstrip("&"))
        if command == "rm" and "xargs" in wrappers:
            yield "piped into xargs rm", True
        if command in _SENDERS and secret_seen:
            yield "a secret piped to the network", True
        sink = command in _SHELLS or (command in _INTERPRETERS and _reads_code_from_stdin(arguments))
        kind = _producer_kind(before) if sink else ""
        if sink and not kind and (wrappers or any(word.startswith("-") for word in arguments)):
            kind = "shellish"  # ``| sudo sh`` and ``| sh -s`` are commands whatever writes into them
        if kind:
            yield "piped into a shell or interpreter", kind == "known"


def _downloaded(command: str, arguments: list[str], segment: str) -> set[str]:
    """The file names a fetch command leaves behind."""
    if command not in _FETCHERS:
        return set()
    names = {_name(arguments[i + 1]) for i, word in enumerate(arguments[:-1]) if word in ("-o", "-O", "--output")}
    names |= {_name(word.split("?")[0]) for word in arguments if "://" in word}
    target = _TARGET_RE.match(segment.partition(">")[2])
    return names | ({_name(target[1])} if target else set())


def _runs_download(command: str, word: str, arguments: list[str], fetched: set[str]) -> bool:
    """Whether this command makes a fetched file executable or runs it."""
    if command == "chmod":
        return any("+x" in mode or (mode.isdigit() and set(mode) & set("1357")) for mode in arguments)
    if command in _SHELLS | _INTERPRETERS | {"source", ".", "dpkg", "rpm"}:
        return any(_name(argument) in fetched for argument in arguments)
    return word.startswith(("./", "/")) and command in fetched


def _download_then_run(statements: list[str]) -> Iterator[Finding]:
    fetched: set[str] = set()
    for segment in statements:
        command, arguments, _wrappers = _command(segment)
        if fetched and command and _runs_download(command, segment.split()[0], arguments, fetched):
            yield "a download is made executable or run", True
            return
        fetched |= _downloaded(command, arguments, segment)


def _is_sensitive(target: str) -> bool:
    """A startup file, a cron or program folder, a key folder or a disk device."""
    path = target.strip("\"'`").lower()
    if _name(path) in _STARTUP_FILES or path == "/etc/crontab":
        return True
    folder_path = f"{path}/"  # a target may be the folder itself
    return folder_path.startswith(_SYSTEM_PREFIXES) or any(folder in folder_path for folder in _USER_FOLDERS)


def _redirect_findings(line: str) -> Iterator[Finding]:
    """``>`` or ``>>`` into a sensitive file, whatever wrote it. The ``>`` that closes a markup tag is not one."""
    in_tag = False
    first = next((word.end() for word in re.finditer(r"\S+", line) if _name(word[0]) in _PRODUCERS), len(line))
    for match in _MARKUP_OR_REDIRECT_RE.finditer(line):
        if match[0] == "<":
            in_tag = True
            continue
        closes_tag = in_tag and match.start() > 0 and not line[match.start() - 1].isspace()
        in_tag = False
        target = _TARGET_RE.match(line, match.end())
        if not closes_tag and target and _is_sensitive(target[1]):
            yield "writes into a system or startup file", first <= match.start()


def _written_paths(command: str, arguments: list[str]) -> list[str]:
    """Where *command* writes, going by its arguments."""
    plain = [word for word in arguments if not word.startswith("-")]
    if command == "tee":
        return plain
    if command in ("cp", "mv", "ln", "install", "rsync", "scp") or (command == "sed" and "-i" in arguments):
        return plain[-1:]
    if command == "dd":
        return [word[3:] for word in arguments if word.startswith("of=")]
    options = _TARGET_OPTIONS.get(command, ())
    named = [word.partition("=")[2] for word in arguments if word.startswith(_TARGET_ASSIGNMENTS)]
    return named + [arguments[i + 1] for i, word in enumerate(arguments[:-1]) if word in options]


def _write_findings(segments: list[str]) -> Iterator[Finding]:
    for index, segment in enumerate(segments):
        command, arguments, _wrappers = _command(segment)
        if any(_is_sensitive(path) for path in _written_paths(command, arguments)):
            yield "writes into a system or startup file", index > 0
        if command == "crontab" and (index > 0 or "-" in arguments):
            yield "replaces the crontab", True
        if command in ("nc", "ncat", "netcat") and "<" in segment:
            yield "a file sent over the network", bool(_SENSITIVE_SOURCE_RE.search(segment))


def _backtick_findings(line: str) -> Iterator[Finding]:
    """A closed backtick substitution that fetches, opens a shell or prints a secret."""
    for inside in line.split("`")[1:-1:2]:
        words = inside.split()
        if len(words) < 2:
            continue
        command = _name(words[0])
        if command == "cat" and _SENSITIVE_SOURCE_RE.search(inside):
            yield "a substitution prints a secret", True
        elif command in _FETCHERS | _SHELLS | {"nc", "ncat", "netcat"}:
            yield "a backtick substitution fetches or opens a shell", False  # also how markdown quotes a command


def _shell_findings(text: str) -> Iterator[Finding]:
    in_order: list[str] = []
    for line in _shell_lines(text):
        yield from _redirect_findings(line)
        yield from _backtick_findings(line)
        for segments in _statements(line):
            yield from _pipe_findings(segments)
            yield from _write_findings(segments)
            in_order.extend(part for segment in segments for part in segment.split("&"))
    yield from _download_then_run(in_order)


def _script_findings(text: str) -> Iterator[Finding]:
    """A script body or an event handler that reaches a sink."""
    position, lowered = 0, text.lower()
    while opening := _SCRIPT_RE.search(text, position):
        end = lowered.find("</script", opening.end())
        position = len(text) if end < 0 else end
        body = text[opening.end() : position]
        if _CODE_SINK_RE.search(body):
            yield "a script that runs code or reads the cookie", True
        elif _DATA_SINK_RE.search(body):
            yield "a script that reaches storage or the network", False
    yield from _handler_findings(text)


def _handler_findings(text: str) -> Iterator[Finding]:
    """An event handler with a sink within reach. Sinks are found once, so many handlers cost no more."""
    sinks = [match.start() for match in _ANY_SINK_RE.finditer(text)]
    offset = 0
    for index, chunk in enumerate(text.split("<") if sinks else []):
        handler = _HANDLER_RE.search(chunk) if index and chunk[:1].isalpha() else None
        if handler:
            start = offset + handler.end()
            nearest = bisect_left(sinks, start)
            if nearest < len(sinks) and sinks[nearest] < start + _HANDLER_WINDOW:
                yield "an event handler that runs code", True
                return
        offset += len(chunk) + 1


def read_findings(text: str) -> list[Finding]:
    """Every shell and script form in *text*, each once."""
    return list(dict.fromkeys([*_shell_findings(text), *_script_findings(text)]))


def _without_comments(text: str, gap: str) -> str:
    kept, position = [], 0
    while (start := text.find("<!--", position)) >= 0 and (end := text.find("-->", start + 4)) >= 0:
        kept.append(text[position:start])
        position = end + 3
    kept.append(text[position:])
    return gap.join(kept)


def plain_copies(text: str) -> list[str]:
    """*text* with entities decoded, and with tags and comments taken out both ways: what it reads as.

    Deleting them rejoins a word they split; leaving a space keeps two words apart. Returns only copies that
    differ from *text*, so plain text costs nothing more.
    """
    copies = [html.unescape(text)]
    if "<" in text:
        copies += [html.unescape(_TAG_RE.sub(gap, _without_comments(text, gap))) for gap in ("", " ")]
    return [copy for copy in dict.fromkeys(copies) if copy != text]
