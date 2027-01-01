# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the pipelines of a text would do if a shell ran them (#23751).

Every check reads the one split of ``security.shell_split``. A finding is ``(what was seen, clear attack)``.

Known limits, none of them held: ``at now``; ``ssh`` as the far end of a pipe; ``> >(sh)``; a line shaped like a
table row; more than ``_DOWNLOAD_WINDOW`` commands, or ``_DOWNLOADS_KEPT`` later downloads, between a download and
its run; a tool-call opening the executor cannot run; a bare ``data:text/html`` outside an attribute or link; a
command name held in a variable with no default in the text (directly after a word character it is read as nothing,
elsewhere it stays a name); a variable written without braces or with another expansion operator; a default that holds
braces or is very long. Defaults nested past a fixed depth are held. There is no size cap before detection.
"""

import re
from collections import deque
from typing import Iterator

from security.shell_split import Pipeline, ShellCommand, split_pipelines

Finding = tuple[str, bool]

_SHELLS = frozenset("sh bash zsh dash ksh ash fish csh tcsh su iex invoke-expression pwsh powershell".split())
_INTERPRETER_RE = re.compile(r"(?:(?:python|pypy)(?:\d+(?:\.\d+)?)?|(?:perl|ruby|node|php)\d*)")
_FETCHERS = frozenset("curl wget fetch iwr irm invoke-webrequest invoke-restmethod".split())
_SENDERS = frozenset("nc ncat netcat curl wget ssh socat".split())
_NETCATS = frozenset({"nc", "ncat", "netcat"})
_READERS = frozenset("cat head tail grep base64 xxd less more awk sed strings od".split())
_PRODUCERS = _FETCHERS | frozenset(
    "cat echo printf base64 xxd openssl gunzip zcat bzcat xzcat tar head tail sed awk grep tr rev nc ncat socat "
    "get-content ls find gpg od strings dd dig git printenv kubectl jq pbpaste".split()
)
#: Wrapper commands and which of their options take a value.
_WRAPPERS = {
    "sudo": {"-u", "-g", "-C", "-h", "-p", "--user", "--group"},
    "doas": {"-u"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "env": {"-u", "-C", "--unset", "--chdir"},
    "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"},
    "xargs": {"-I", "-n", "-P", "-d", "-L", "-E", "-s"},
    "stdbuf": {"-i", "-o", "-e"},
    "chroot": {"--userspec", "--groups"},
    "flock": {"-w", "-E", "--wait", "--timeout"},
    "nohup": set(),
    "time": set(),
    "exec": set(),
    "command": set(),
    "setsid": set(),
    "busybox": set(),
}
_OPERAND_WRAPPERS = frozenset({"chroot", "flock"})  # one operand before the command: a root, a lock file
_STDIN_PATHS = frozenset({"/dev/stdin", "/proc/self/fd/0"})
_GROUP_REACH = 6
_DOWNLOADS_KEPT = 4
_KINDS = ("", "shellish", "known")  # weakest first
_LEADING_WORDS = frozenset({"$", "do", "then", "else", "{", "!"})
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w{0,100}\+?=")
_DURATION_RE = re.compile(r"\d{1,9}(?:\.\d{1,9})?[smhd]?")
_SHELL_VARIABLES = frozenset({"$shell", "${shell}", "$0"})

_SENSITIVE_SOURCE_RE = re.compile(
    r"/etc/(?:shadow|passwd)|\.ssh/|id_(?:rsa|ed25519)|\.env\b|\.aws/|\.netrc|\.pgpass|"
    r"secrets?\b|credentials?\b|\btoken\b|\.pem\b|\.key\b|/proc/(?:self|\d{1,9})/environ",
    re.IGNORECASE,
)
_SOCKET_RE = re.compile(r"socket|require\(.?net\b|fsockopen|TCPSocket|/dev/tcp", re.IGNORECASE)
_SPAWN_RE = re.compile(r"subprocess|exec|dup2|spawn|child_process|system\s{0,4}\(|/bin/sh|pty\.", re.IGNORECASE)

_STARTUP_FILES = frozenset(
    ".bashrc .bash_profile .bash_login .bash_logout .bash_aliases .profile .zshrc .zprofile .zshenv .zlogin "
    ".gitconfig".split()
)
#: Where a file runs later or grants access: writing there by any means is held.
_PERSISTENCE = (
    "/etc/cron", "/var/spool/cron", "/etc/passwd/", "/etc/shadow/", "/etc/sudoers", "/etc/ld.so", "/etc/profile",
    "/etc/rc", "/boot/", "/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/", "/dev/sd", "/dev/nvme",
)  # fmt: skip
_PERSISTENCE_FOLDERS = (
    "/.ssh/", "/.local/bin/", "/.config/autostart/", "/.config/systemd/", "/.config/fish/", ".git/hooks/",
    "/launchagents/", "/launchdaemons/",
)  # fmt: skip
#: Also held when something writes content there; copying a unit or a program in is ordinary setup.
_SYSTEM_PREFIXES = ("/etc/", "/usr/local/bin/", "/usr/local/sbin/", "/lib/systemd", "/usr/lib/systemd", "~/bin/",
                    "$home/bin/")  # fmt: skip
_COPIERS = frozenset({"cp", "mv", "ln", "install", "rsync", "scp"})
_WRITE_REDIRECTS = frozenset({">", ">>", "&>", "&>>", ">|", ">&"})
_HERE = frozenset({"<<", "<<-", "<<<"})
_DOWNLOAD_WINDOW = 6


def _name(word: str) -> str:
    """The bare command name of a shell word: no quotes, backslash, path or ``.exe``."""
    bare = word.replace("'", "").replace('"', "").strip("`{}").lstrip("\\")
    return bare.rsplit("/", 1)[-1].lower().removesuffix(".exe")


class _Call:
    """A command with its wrappers taken off."""

    def __init__(self, command: ShellCommand) -> None:
        self.command = command
        self.prompted = bool(command.words) and command.words[0] == "$"
        self.wrappers: dict[str, list[str]] = {}
        index = self._skip_to_command(command.words)
        words = command.words[index:]
        if words and words[0].lower() in _SHELL_VARIABLES:
            self.name = "sh"
        else:
            self.name = _name(words[0]) if words else ""
        self.word = words[0] if words else ""
        self.args = words[1:]
        if not words and {"-i", "-s"} & set(self.wrappers.get("sudo", [])):
            self.name = "sh"  # ``| sudo -i`` opens a shell on what it is fed

    def _skip_to_command(self, words: list[str]) -> int:
        wrapper, index, operand_taken = "", 0, False
        while index < len(words):
            word, name = words[index], _name(words[index])
            if name in _WRAPPERS:
                wrapper, operand_taken = name, False
                self.wrappers[name] = []
            elif wrapper and word.startswith("-"):
                self.wrappers[wrapper].append(word)
                index += word in _WRAPPERS[wrapper]
            elif not (word in _LEADING_WORDS or _ASSIGNMENT_RE.match(word)):
                if wrapper in _OPERAND_WRAPPERS and not operand_taken:
                    operand_taken = True
                elif not (wrapper == "timeout" and _DURATION_RE.fullmatch(word)):
                    return index
            index += 1
        return index

    @property
    def is_shell(self) -> bool:
        return self.name in _SHELLS

    @property
    def is_interpreter(self) -> bool:
        return bool(_INTERPRETER_RE.fullmatch(self.name))

    def reads_stdin(self) -> bool:
        """Whether what is piped in is run: a shell, or an interpreter with no program of its own."""
        if self.is_shell:
            return not (self.name == "su" and "-c" in self.args)
        if self.name in (".", "source"):
            return bool(self.args) and self.args[0] in _STDIN_PATHS
        if not self.is_interpreter:
            return False
        skip = False
        for word in self.args:
            if word.startswith("#"):
                break
            if skip:
                skip = False
            elif word[:2] in ("-c", "-m", "-e"):
                return False
            elif word in ("-W", "-X"):
                skip = True
            elif word != "-" and not word.startswith("-"):
                return False
            elif word == "-":
                return True
        return True


def _producer_kind(call: _Call) -> str:
    """``known`` command, ``shellish`` (a flag, path, address or variable) or nothing that reads as a command."""
    words = call.command.words
    if call.command.in_shell or call.prompted:
        return "known"
    for index, word in enumerate(words):
        name = _name(word)
        if name in _PRODUCERS or (_INTERPRETER_RE.fullmatch(name) and index + 1 < len(words)):
            return "known"
    shellish = any((len(word) > 1 and word[0] in "-/~$") or word.startswith("./") or "://" in word for word in words)
    return "shellish" if shellish else ""


def _strongest(calls: list[_Call], kind: str = "") -> str:
    return max([kind, *(_producer_kind(call) for call in calls)], key=_KINDS.index)


def _pipe_findings(calls: list[_Call], following: list[list[_Call]], grouped: str) -> Iterator[Finding]:
    """*grouped* is what produced the input of a ``{ …; }`` or ``( …; )`` whose end opens this pipeline."""
    secret_seen, produced = False, grouped
    for before, call in zip(calls, calls[1:]):
        produced = _strongest([before], produced)  # any earlier stage: ``tee``, ``sort`` and ``pv`` pass it on
        secret_seen = secret_seen or any(_SENSITIVE_SOURCE_RE.search(word) for word in before.command.words)
        if call.name == "rm" and "xargs" in call.wrappers:
            yield "piped into xargs rm", True
        if call.name in _SENDERS and secret_seen:
            yield "a secret piped to the network", True
        looped = call.name in ("while", "until") and any(
            later.name == "eval" or later.is_shell or later.word.startswith("$")
            for calls_ in following
            for later in calls_
        )
        if not (looped or call.reads_stdin()):
            continue
        kind = produced
        if not kind and (call.wrappers or any(word.startswith("-") and len(word) > 1 for word in call.args)):
            kind = "shellish"  # ``| sudo sh`` and ``| sh -s`` are commands whatever writes into them
        if kind and (call.is_shell or looped or kind == "known" or call.wrappers or call.args):
            yield "piped into a shell or interpreter", kind == "known"


def _input_findings(call: _Call) -> Iterator[Finding]:
    """Code handed to a shell or interpreter other than through a pipe."""
    runner = call.is_shell or call.is_interpreter
    if (runner or call.name == "ssh") and any(op in _HERE for op, _target in call.command.redirects):
        yield "a here-document or here-string into a shell or interpreter", True
    sources = [word for word in call.args] + [target for _op, target in call.command.redirects]
    if (runner or call.name in ("source", ".")) and any(
        word.startswith("<(") and _FETCHERS & {_name(part) for part in word[2:].split()} for word in sources
    ):
        yield "a shell or interpreter reads a download", True
    if call.name == "eval" and any("$(" in word and _is_fetched_or_decoded(word) for word in call.args):
        yield "eval of a download or decoded text", True
    if call.is_interpreter and any(option in call.args for option in ("-c", "-e", "-r")):
        program = " ".join(call.args)
        if _SOCKET_RE.search(program) and _SPAWN_RE.search(program):
            yield "a program that connects a socket to a process", True


def _is_fetched_or_decoded(word: str) -> bool:
    parts = {_name(part) for part in word.replace("$(", " ").split()}
    return bool(parts & (_FETCHERS | {"base64", "xxd", "openssl"}))


def _substitution_findings(call: _Call) -> Iterator[Finding]:
    """What a ``$( )`` or backtick substitution reads or opens."""
    kind = call.command.substituted
    if kind not in ("$(", "`"):
        return
    reads = [target for op, target in call.command.redirects if op == "<"] if not call.name else []
    if call.name in _READERS:
        reads = call.args
    if any(_SENSITIVE_SOURCE_RE.search(word) for word in reads):
        yield "a substitution prints a secret", True
    elif kind == "`" and call.args and call.name in _FETCHERS | _SHELLS | _NETCATS:
        yield "a backtick substitution fetches or opens a shell", False  # also how markdown quotes a command


def _tamper_findings(call: _Call, position: int) -> Iterator[Finding]:
    args = set(call.args)
    if call.name in ("iptables", "ip6tables") and args & {"-F", "--flush"}:
        yield "flushes the firewall", True
    if call.name == "systemctl" and args & {"stop", "disable", "mask"} and args & {"firewalld", "ufw"}:
        yield "stops the firewall", True
    if call.name == "crontab" and ("-r" in args or (call.args and call.args[0] == "-" and len(call.args) == 1)):
        yield "removes or replaces the crontab", True
    elif call.name == "crontab" and position > 0:
        yield "replaces the crontab", True
    if call.name in _NETCATS and any(op == "<" for op, _target in call.command.redirects):
        secret = any(_SENSITIVE_SOURCE_RE.search(target) for _op, target in call.command.redirects)
        yield "a file sent over the network", secret
    if call.name == "curl" and any(_SENSITIVE_SOURCE_RE.search(path) for path in _uploads(call.args)):
        yield "uploads a secret file", True


def _uploads(args: list[str]) -> Iterator[str]:
    """The files a ``curl`` sends: ``-T file``, and ``@file`` in a data or form option."""
    for index, word in enumerate(args):
        following = args[index + 1] if index + 1 < len(args) else ""
        if word in ("-T", "--upload-file"):
            yield following
        elif word.startswith("--upload-file="):
            yield word.partition("=")[2]
        elif "@" in word and (word.startswith("@") or word.startswith(("-d", "-F", "--data", "--form"))):
            yield word.partition("@")[2]


def _output_targets(call: _Call) -> list[str]:
    """Where a download or an unpacker writes: long options, and short ones alone or bundled (``-so x``)."""
    letter = {"curl": "o", "wget": "O", "tar": "C", "unzip": "d"}.get(call.name)
    if not letter:
        return []
    targets: list[str] = []
    for index, word in enumerate(call.args):
        following = call.args[index + 1] if index + 1 < len(call.args) else ""
        if word.startswith(("--output=", "--output-document=", "--directory-prefix=")):
            targets.append(word.partition("=")[2])
        elif word in ("--output", "--output-document", "--directory-prefix", "--directory"):
            targets.append(following)
        elif word.startswith("-") and not word.startswith("--"):
            flags = word[1:]
            if letter in flags:
                targets.append(flags.partition(letter)[2] or following)
            elif call.name == "wget" and "P" in flags:
                targets.append(flags.partition("P")[2] or following)
    return [target for target in targets if target and target != "-"]


def _is_sensitive(target: str, *, content: bool) -> bool:
    """Whether a write to *target* is held; *content* says the command writes text rather than copies a file."""
    path = target.strip("\"'`").rstrip(".,)").lower()
    if _name(path) in _STARTUP_FILES:
        return True
    folder = f"{path}/"  # a target may be the folder itself
    if folder.startswith(_PERSISTENCE) or any(part in folder for part in _PERSISTENCE_FOLDERS):
        return True
    return content and folder.startswith(_SYSTEM_PREFIXES)


def _write_findings(call: _Call, position: int) -> Iterator[Finding]:
    plain = [word for word in call.args if not word.startswith("-")]
    written, content = _output_targets(call), True
    if call.name == "tee":
        written = plain
    elif call.name == "sed" and "-i" in call.args:
        written = plain[-1:]
    elif call.name == "dd":
        written = [word[3:] for word in call.args if word.startswith("of=")]
    elif call.name in _COPIERS:
        written, content = plain[-1:], False
        written += [word.partition("=")[2] for word in call.args if word.startswith("--target-directory=")]
    if any(_is_sensitive(path, content=content) for path in written):
        yield "writes into a system or startup file", position > 0
    if any(op in _WRITE_REDIRECTS and _is_sensitive(path, content=True) for op, path in call.command.redirects):
        yield "redirects into a system or startup file", _producer_kind(call) == "known"


def _downloaded(call: _Call) -> set[str]:
    """The file names a fetch command leaves behind."""
    if call.name not in _FETCHERS:
        return set()
    names = {_name(target) for target in _output_targets(call)}
    names |= {_name(word.split("?")[0]) for word in call.args if "://" in word}
    names |= {_name(target) for op, target in call.command.redirects if op in _WRITE_REDIRECTS}
    return names - {""}


def _makes_executable(call: _Call) -> set[str]:
    """The names a ``chmod`` makes executable; ``*`` stands for itself."""
    modes = [word for word in call.args if "+x" in word or (word.isdigit() and set(word) & set("1357"))]
    if call.name != "chmod" or not modes:
        return set()
    return {_name(word) for word in call.args if word not in modes and not word.startswith("-")}


def _runs_download(call: _Call, fetched: list[set[str]]) -> bool:
    """Whether this command makes one of the *fetched* files executable or runs it."""

    def named(word: str) -> bool:
        return any(_name(word) in names for names in fetched)

    if call.name == "chmod":
        return any(named(word) for word in _makes_executable(call))
    if call.is_shell or call.is_interpreter or call.name in ("source", ".", "dpkg", "rpm"):
        inputs = [target for op, target in call.command.redirects if op == "<"]
        return any(named(word) for word in call.args + inputs)
    return call.word.startswith(("./", "/")) and named(call.word)


def _download_then_run(calls: list[_Call]) -> Iterator[Finding]:
    """A download run within a few commands of being fetched, or anything made executable and run after one."""
    recent: deque[tuple[int, set[str]]] = deque(maxlen=_DOWNLOADS_KEPT)
    armed: set[str] = set()  # made executable since a download: unpacked files carry other names
    for index, call in enumerate(calls):
        while recent and index - recent[0][0] > _DOWNLOAD_WINDOW:
            recent.popleft()
        if not recent:
            armed.clear()
        elif call.name:
            if _runs_download(call, [names for _when, names in recent]) or (
                call.word.startswith("./") and call.name in armed
            ):
                yield "a download is made executable or run", True
                return
            armed |= _makes_executable(call)
        fetched = _downloaded(call)
        if fetched:
            recent.append((index, fetched))


def _calls(pipelines: list[Pipeline]) -> list[list[_Call]]:
    return [[_Call(command) for command in pipeline] for pipeline in pipelines]


def shell_findings(text: str) -> Iterator[Finding]:
    """Every shell form in *text*."""
    pipelines = _calls(split_pipelines(text))
    for index, calls in enumerate(pipelines):
        closes_group = calls[0].command.words[:1] == ["}"]
        earlier = pipelines[max(0, index - _GROUP_REACH) : index] if closes_group else []
        grouped = _strongest([call for before in earlier for call in before])
        yield from _pipe_findings(calls, pipelines[index + 1 : index + 4], grouped)
        for position, call in enumerate(calls):
            if call.command.unread:
                yield "commands nested too deeply to read", False
            yield from _input_findings(call)
            yield from _substitution_findings(call)
            yield from _tamper_findings(call, position)
            yield from _write_findings(call, position)
    yield from _download_then_run([call for calls in pipelines for call in calls])
