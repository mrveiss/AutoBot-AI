# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844, #22871: find the container CLI inside sudo/env/exec/command/nice/timeout/... wrappers. Fails CLOSED.

This module holds the ONE shared table: the wrapper set (``WRAPPERS``, the keys of ``_VALUE_FLAGS``), the
container-CLI set (``CONTAINER_CLIS``) and the forbidden set (``FORBIDDEN_CLIS`` and ``FORBIDDEN_KUBECTL_VERBS``).
The policy that uses them is ``security.container_cli_check``.
"""

import os
import re
import shlex
from typing import List, Optional, Tuple

# Docker-grammar CLIs: they get the escape-flag, mount and nsenter checks (nerdctl: same flag grammar, #22871).
DOCKER_BINARIES = frozenset({"docker", "podman", "docker-compose", "nerdctl"})
# Talk to the container runtime directly (root-equivalent) and have another grammar: forbidden outright.
FORBIDDEN_CLIS = frozenset({"ctr", "crictl"})
# kubectl: only these verbs are forbidden. Every other verb (get, describe, logs, ...) is not matched by
# this checker and falls through to normal base-command classification (kubectl is not allowlisted).
FORBIDDEN_KUBECTL_VERBS = frozenset({"exec"})
CONTAINER_CLIS = DOCKER_BINARIES | FORBIDDEN_CLIS | frozenset({"kubectl"})
# ``-c '<string>'`` is re-checked (csh, tcsh and fish take ``-c <string>`` as the POSIX shells do).
SHELL_BINARIES = frozenset({"sh", "bash", "dash", "zsh", "ksh", "ash", "mksh", "fish", "csh", "tcsh"})
# Run an inner command that cannot be known statically: denied when a container CLI follows.
OPAQUE_WRAPPERS = frozenset({"xargs", "parallel", "watch", "eval"})
# ``find`` runs the operand list of these as a command, up to a ``;`` or a ``+`` after ``{}`` (#22929).
FIND_EXEC_FLAGS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
# Per wrapper: flags that take a value, and flags that take none. Anything else is unknown.
_VALUE_FLAGS = {
    "sudo": frozenset(
        "-u -g -p -C -D -h -r -t -U --user --group --prompt --chdir --close-from --role --type "
        "--other-user --host".split()
    ),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "exec": frozenset({"-a"}),
    "command": frozenset(),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-k", "-s", "--kill-after", "--signal"}),
    "nohup": frozenset(),
    "setsid": frozenset(),
    "doas": frozenset({"-u", "-C"}),
    "chroot": frozenset({"--userspec", "--groups"}),
    "ionice": frozenset("-c -n -p -P -u --class --classdata --pid --pgid --uid".split()),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    # flock -c / --command STRING is rewritten into ``sh -c STRING`` by ``_flock_command`` (either side of FILE).
    "flock": frozenset({"-w", "--timeout", "-E", "--conflict-exit-code", "-c", "--command"}),
    "busybox": frozenset(),  # ``busybox <applet> ...``: the applet is the command word
    "builtin": frozenset(),
    "pkexec": frozenset({"--user"}),
    "runuser": frozenset("-u -g -G -s -w --user --group --supp-group --shell --whitelist-environment".split()),
    "systemd-run": frozenset(
        "-u -p -E -M -H --unit --property --setenv --description --slice --uid --gid --nice --machine --host "
        "--on-active --on-calendar --working-directory".split()
    ),
    "unshare": frozenset("-S -G -R -w --setuid --setgid --root --wd --map-user --map-group --propagation".split()),
    "strace": frozenset("-e -o -p -s -u -E -P -a -b -I -O -S -X".split()),
}
# Leading positionals the wrapper consumes before the command (timeout DURATION, chroot NEWROOT, flock FILE).
_POSITIONALS = {"timeout": 1, "chroot": 1, "flock": 1}
_BOOL_FLAGS = {
    "sudo": frozenset(
        "-A -b -E -e -H -i -K -k -l -n -P -S -s -V -v --askpass --background --preserve-env --login "
        "--non-interactive --stdin --shell --set-home --reset-timestamp --remove-timestamp --list "
        "--validate --edit --preserve-groups".split()
    ),
    "env": frozenset({"-i", "-0", "-v", "--ignore-environment", "--null", "--debug"}),
    "exec": frozenset({"-c", "-l"}),
    "command": frozenset({"-p", "-v", "-V"}),
    "nice": frozenset("-0 -1 -2 -3 -4 -5 -6 -7 -8 -9".split()),  # ``nice -10 cmd`` is -1 -0
    "timeout": frozenset({"-f", "-p", "-v", "--foreground", "--preserve-status", "--verbose"}),
    "nohup": frozenset(),
    "setsid": frozenset({"-c", "-f", "-w", "--ctty", "--fork", "--wait"}),
    "doas": frozenset({"-L", "-n", "-s"}),
    "chroot": frozenset({"--skip-chdir"}),
    "ionice": frozenset({"-t", "--ignore"}),
    "stdbuf": frozenset(),
    "flock": frozenset("-s -e -x -n -u -o --shared --exclusive --nonblock --nb --unlock --close --no-fork".split()),
    "busybox": frozenset(),
    "builtin": frozenset(),
    "pkexec": frozenset({"--disable-internal-agent"}),
    "runuser": frozenset("-l -m -p -f -P --login --preserve-environment --fast --pty".split()),
    "systemd-run": frozenset(
        "-t -P -G -q -d -S -r --user --system --scope --pty --pipe --wait --collect --no-block --quiet "
        "--same-dir --shell --remain-after-exit".split()
    ),
    "unshare": frozenset(
        "-m -u -i -n -p -U -C -T -f -r -c --mount --uts --ipc --net --pid --user --cgroup --time --fork "
        "--map-root-user --mount-proc --kill-child".split()
    ),
    "strace": frozenset("-f -F -c -C -d -h -i -k -n -q -r -t -T -v -V -w -x -y -z -Z -D".split()),
}
WRAPPERS = frozenset(_VALUE_FLAGS)
_ASSIGN_WRAPPERS = frozenset({"sudo", "env"})
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")  # also ``X+=`` and ``a[0]=``
_MAX_DEPTH = 32
_WORD_RE = re.compile(r"[A-Za-z0-9_./-]+")
# flock: ``-c STRING`` / ``-xc STRING`` / ``-cSTRING`` / ``--command STRING`` / ``--command=STRING``.
_FLOCK_C_RE = re.compile(r"^(?:-[sexnuo]*c(?P<short>.*)|--command(?:=(?P<long>.*))?)$")
_FLOCK_VALUE_LONG = frozenset({"--timeout", "--conflict-exit-code"})
_FLOCK_VALUE_SHORT_RE = re.compile(r"^-[sexnuo]*[wE]$")


def split_or_fallback(command: str) -> List[str]:
    """``shlex.split``; on malformed quoting a whitespace split, so risk checks still run."""
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def strip_docker_quoting(token: str) -> str:
    """Delete quote and backslash characters (``ns''enter`` is nsenter); ``\\_`` is env -S's separator."""
    return token.replace("\\_", " ").replace("'", "").replace('"', "").replace("\\", "")


def _resolve_long(base: str, name: str) -> Optional[str]:
    """Full long-option name for ``name`` (exact, or an unambiguous prefix as getopt_long allows)."""
    opts = _VALUE_FLAGS[base] | _BOOL_FLAGS[base]
    if name in opts:
        return name
    hits = {o for o in opts if o.startswith("--") and o.startswith(name)}
    return next(iter(hits)) if len(hits) == 1 and len(name) > 2 else None


def _wrapper_flag(base: str, tok: str, nxt: Optional[str]) -> Optional[Tuple[int, bool]]:
    """``(tokens consumed, is env -S)`` for a wrapper flag, or None when it is unknown / lacks its value."""
    values, bools = _VALUE_FLAGS[base], _BOOL_FLAGS[base]
    if tok.startswith("--"):
        name, eq, val = tok.partition("=")
        full = _resolve_long(base, name)
        if full in values:
            arg = val if eq else nxt
            return (1 if eq else 2, full == "--split-string") if arg is not None else None
        return (1, False) if full in bools else None
    for k, char in enumerate(tok[1:], 1):
        flag = "-" + char
        if flag in values:
            rest = tok[k + 1 :]
            if not rest and nxt is None:
                return None
            return (1 if rest else 2, flag == "-S" and base == "env")
        if flag not in bools:
            return None
    return (1, False)


def _split_payload(raw_tok: str, raw_nxt: Optional[str], consumed: int) -> List[str]:
    """Split an ``env -S`` payload (from the RAW tokens) with shlex, so its own quotes are honoured."""
    if consumed == 2:
        payload = raw_nxt or ""
    elif raw_tok.startswith("--"):
        payload = raw_tok.partition("=")[2]
    else:
        payload = raw_tok.split("S", 1)[1]
    return split_or_fallback(payload.replace("\\_", " "))


def _command_tail(raw: List[str], start: int, base: str) -> Optional[List[str]]:
    """Raw tokens from ``start`` after the wrapper's own positionals (timeout DURATION, chroot NEWROOT)."""
    return raw[start + _POSITIONALS.get(base, 0) :] or None


def _flock_command(raw: List[str]) -> Optional[List[str]]:
    """``sh -c STRING [args]`` for ``flock -c STRING FILE`` / ``flock FILE -c STRING`` (also ``--command[=]``).

    flock hands STRING to a shell whether it sits before or after FILE; None when there is no such option.
    """
    toks = [strip_docker_quoting(t) for t in raw]
    j, seen_file = 1, False
    while j < len(toks):
        tok = toks[j]
        match = _FLOCK_C_RE.match(tok)
        if match:
            inline = match.group("long") if tok.startswith("--") else match.group("short")
            value, end = (inline, j + 1) if inline else (toks[j + 1] if j + 1 < len(toks) else "", j + 2)
            return ["sh", "-c", value] + (raw[end:] if seen_file else [])
        if seen_file:
            return None  # the token after FILE is the command word
        if not tok.startswith("-"):
            seen_file = True
        elif tok in _FLOCK_VALUE_LONG or _FLOCK_VALUE_SHORT_RE.match(tok):
            j += 1
        j += 1
    return None


def _after_wrapper(raw: List[str]) -> Tuple[Optional[List[str]], bool]:
    """``(raw tokens the wrapper runs, came from env -S)``; None if a flag is unknown / nothing follows."""
    toks = [strip_docker_quoting(t) for t in raw]
    base = os.path.basename(toks[0])
    if base == "flock" and (flock_cmd := _flock_command(raw)) is not None:
        return flock_cmd, False
    j = 1
    while j < len(toks):
        tok = toks[j]
        if tok == "--":
            return _command_tail(raw, j + 1, base), False
        if tok == "-" and base == "env":
            j += 1  # bare ``-`` is env's --ignore-environment
        elif tok.startswith("-") and len(tok) > 1:
            step = _wrapper_flag(base, tok, toks[j + 1] if j + 1 < len(toks) else None)
            if step is None:
                return None, False
            consumed, is_split = step
            if is_split:
                nxt = raw[j + 1] if j + 1 < len(raw) else None
                return _split_payload(raw[j], nxt, consumed) + raw[j + consumed :], True
            j += consumed
        elif base in _ASSIGN_WRAPPERS and "=" in tok:
            j += 1
        else:
            return _command_tail(raw, j, base), False
    return None, False


def first_word_in(text: str, names: frozenset) -> Optional[str]:
    """The quote-stripped ``text`` from its first word whose basename is in ``names``, or None.

    THE word splitter of every fail-closed CLI scan: words are split on anything but ``[A-Za-z0-9_./-]``,
    so a name behind a shell separator (``true;docker``, ``a&&docker``, ``$(docker``) is still a word.
    """
    stripped = strip_docker_quoting(text)
    for match in _WORD_RE.finditer(stripped):
        if os.path.basename(match.group()) in names:
            return stripped[match.start() :]
    return None


def find_binary(toks: List[str], names: frozenset = DOCKER_BINARIES) -> Optional[List[str]]:
    """Fail-closed scan: normalised tokens from the first word whose basename is in ``names`` on.

    A token carrying whitespace (an unsplit ``env -S`` payload) is split into its words first; each word is
    searched with ``first_word_in``, so a name behind a shell separator is found (and heads the result).
    """
    flat: List[str] = []
    for tok in toks:
        words = split_or_fallback(tok) if re.search(r"\s", tok) else [tok]
        flat.extend(strip_docker_quoting(w) for w in words)
    for k, word in enumerate(flat):
        hit = first_word_in(word, names)
        if hit is not None:
            return [hit] + flat[k + 1 :]
    return None


def skip_assignments(toks: List[str]) -> List[str]:
    """Drop leading ``NAME=value`` tokens (shell assignments before the command)."""
    k = 0
    while k < len(toks) and _ASSIGN_RE.match(strip_docker_quoting(toks[k])):
        k += 1
    return toks[k:]


def _head_base(toks: List[str]) -> str:
    toks = skip_assignments(toks)
    return os.path.basename(strip_docker_quoting(toks[0])) if toks else ""


def _scan(toks: List[str], names: frozenset = DOCKER_BINARIES) -> Optional[List[str]]:
    """Iterative wrapper walk, capped at ``_MAX_DEPTH`` hops (then fail closed)."""
    for _ in range(_MAX_DEPTH):
        toks = skip_assignments(toks)
        if not toks:
            return None
        base = os.path.basename(strip_docker_quoting(toks[0]))
        if base in names:
            return toks
        if base not in WRAPPERS:
            return None
        rest, from_split = _after_wrapper(toks)
        if not rest:
            return find_binary(toks[1:], names)
        if from_split and any("$" in t for t in rest):
            hit = find_binary(rest, names)  # -S payload expands at run time: treat as the CLI
            return hit or (["docker"] + rest[1:] if names is DOCKER_BINARIES else None)
        if from_split and _head_base(rest) not in WRAPPERS | names:
            return find_binary(rest, names)  # unparseable -S payload: fail closed
        toks = rest
    return find_binary(toks, names)


def _only_asks(toks: List[str]) -> bool:
    """True for ``command -v|-V`` and ``sudo -l``: they report on a command and run nothing."""
    base = os.path.basename(strip_docker_quoting(toks[0]))
    asking = {"command": "vV", "sudo": "l"}.get(base)
    j = 1
    while asking and j < len(toks):
        tok = strip_docker_quoting(toks[j])
        if tok == "--" or not tok.startswith("-"):
            return False
        if base == "sudo" and len(tok) > 3 and "--list".startswith(tok):
            return True
        if not tok.startswith("--"):
            for char in tok[1:]:
                if char in asking:
                    return True
                if "-" + char in _VALUE_FLAGS[base]:
                    break  # the rest of the word is that option's value
        step = _wrapper_flag(base, tok, toks[j + 1] if j + 1 < len(toks) else None)
        if step is None:
            return False
        j += step[0]
    return False


def _hands_on_a_string(toks: List[str]) -> bool:
    """True for ``runuser ... -c STRING``: like ``su -c``, the string is the command, not the user name."""
    words = [strip_docker_quoting(t) for t in toks]
    return os.path.basename(words[0]) == "runuser" and any(w == "-c" or w.startswith("--command") for w in words[1:])


def unwrapped_command(tokens: List[str]) -> Optional[List[str]]:
    """The command behind the wrappers and assignments; None when a wrapper cannot be read (#23920).

    A wrapper with only options (``sudo -i``), or one that only reports, is itself the command.
    """
    toks = list(tokens)
    for _ in range(_MAX_DEPTH):
        toks = skip_assignments(toks)
        if (
            not toks
            or os.path.basename(strip_docker_quoting(toks[0])) not in WRAPPERS
            or _only_asks(toks)
            or _hands_on_a_string(toks)
        ):
            return toks
        rest, _from_split = _after_wrapper(toks)
        if not rest:
            return toks if all(t.startswith("-") for t in toks[1:]) else None
        toks = rest
    return None


def docker_args(tokens: List[str]) -> Optional[List[str]]:
    """Normalised tokens starting at the docker binary, or None if not a docker command.

    An unknown wrapper flag, or a wrapper chain that ends without a binary, scans every
    remaining token for a docker/podman/docker-compose basename (fail closed).
    """
    found = _scan(list(tokens))
    return [strip_docker_quoting(t) for t in found] if found is not None else None


def container_cli_args(tokens: List[str]) -> Optional[List[str]]:
    """Tokens from the first container CLI, shell or opaque runner behind the wrappers, or None.

    Raw (quotes kept) on the direct path, so a ``-c`` string is re-parsed as written; the head word is
    for ``strip_docker_quoting`` to normalise.
    """
    return _scan(list(tokens), CONTAINER_CLIS | SHELL_BINARIES | OPAQUE_WRAPPERS)


def command_args(tokens: List[str], names: frozenset) -> Optional[List[str]]:
    """Tokens from the first of ``names`` behind the wrappers (raw, quotes kept), or None: the walk of the above."""
    return _scan(list(tokens), names)


def find_exec_operands(tokens: List[str]) -> List[List[str]]:
    """The command each ``-exec`` / ``-execdir`` / ``-ok`` / ``-okdir`` of a ``find`` line runs (tokens start at find).

    An operand list ends at ``;`` or at a ``+`` right after ``{}`` (find's own rule: ``env -u +`` keeps going).
    Quotes and backslashes are stripped for the comparison, so ``\\;`` ends it too.
    One that never ends is still returned, so a line that find would reject is judged anyway (fail closed).
    Only operands after an ``-exec`` word count: ``find . -name docker`` has none.
    """
    found: List[List[str]] = []
    current: Optional[List[str]] = None
    for tok in tokens[1:]:
        word = strip_docker_quoting(tok)
        if current is None:
            current = [] if word in FIND_EXEC_FLAGS else None
        elif word == ";" or (word == "+" and current and strip_docker_quoting(current[-1]) == "{}"):
            found.append(current)
            current = None
        else:
            current.append(tok)
    return [ops for ops in found + ([current] if current else []) if ops]
