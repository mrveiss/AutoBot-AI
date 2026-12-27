# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which Redis settings a file gives, read by the file's own structure (#17551).

For ``redis_open_without_password_17551_test``. Every Redis in a file is judged by itself:

* YAML is parsed; a container is its image, its command and its environment, and a command stays a list of
  arguments. A text inside it (``content: |``, ``shell: |``) is read again as what it can be.
* A shell script or a unit is read command by command, with quotes, continued lines and here-documents.
* A Redis configuration is read line by line: the first word is the setting, the rest its value.

Jinja is not evaluated. An expression stands for the Redis name or path it quotes, or for an unknown value, and both
branches of a condition are read; a password inside ``{% if %}`` counts as one that may be missing. A YAML template
that does not parse even so falls back to :func:`_plain_text`, one rule for the whole file.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

import yaml

from tools.lint._comment_syntax import blank_jinja_comments, code_text

#: The packaged launcher. It switches protected mode off itself, and so do the images (#17444).
LAUNCHER = "redis-stack-server"
_PROGRAMS = {"redis-server", LAUNCHER}
_IMAGES = {"redis", "redis-stack", LAUNCHER}
_ARGS_VARIABLE = "REDIS_ARGS"
_PASSWORDS = ("requirepass", "aclfile")
#: What a password setting inside a condition is renamed to: it may be missing when the file is rendered.
_MAYBE = "maybe-"

_EXPRESSION = re.compile(r"\{\{.*?\}\}", re.S)
_QUOTED_REDIS = re.compile(r"[\"']([^\"'\s]*redis[^\"'\s]*)[\"']")
_TAG = re.compile(r"\{%[-+]?\s*(\w+).*?%\}", re.S)
_PASSWORD_WORD = re.compile(rf"\b(?={'|'.join(_PASSWORDS)})")

_HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*([\"']?)(\w+)\1(?P<rest>[^\n]*)\n(?P<body>.*?)^[ \t]*\2[ \t]*$", re.S | re.M)
#: One piece of a shell text. ``#`` opens a comment only where a word would begin: ``/tmp/redis#log`` is one word.
#: The shared comment stripper and ``shlex`` both cut that word (#23197).
_PIECE = re.compile(
    r"""(?P<gap>(?:[ \t\r]|\\\n)+)
    | (?P<note>\#[^\n]*)
    | (?P<redirect>\d*(?:&>>?|[<>]{1,3}&?)[ \t]*[^\s;&|()<>]*)
    | (?P<word>(?:\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`|[^\s;&|()<>'"`\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+)
    | (?P<end>.)""",
    re.X | re.S,
)
#: A command inside a word, ``$(...)`` or in backticks: the word goes on after it, and it is read by itself.
_SUBSTITUTED = re.compile(r"\$\((?P<new>(?:[^()]|\([^()]*\))*)\)|`(?P<old>[^`]*)`")
_ASSIGNED = re.compile(r"(?:.*=)?(?P<name>\w+)=(?P<flags>--.*)", re.S)
#: ``${NAME:-value}`` of a shell or a compose file.
_DEFAULT = re.compile(r"\$\{\w+:?-([^{}]*)\}")
#: Options of ``docker run`` whose value can look like an image.
_NAMING_OPTIONS = set(
    "--name --link --network --net --network-alias --hostname -h --volumes-from -v --volume -l".split()
)
_QUOTING = re.compile(r"""'(?P<raw>[^']*)'|"(?P<text>(?:[^"\\]|\\.)*)"|\\(?P<one>.)""", re.S)


class RedisSettings(NamedTuple):
    """What one Redis is given: its addresses, whether protected mode is off, whether a password is always set."""

    binds: tuple[str, ...] = ()
    unprotected: bool = False
    password: bool = False

    def also(self, other: RedisSettings) -> RedisSettings:
        return RedisSettings(
            self.binds + other.binds, self.unprotected or other.unprotected, self.password or other.password
        )

    def can_be_open(self) -> bool:
        """No ``bind`` means every interface."""
        reachable = not self.binds or not all(map(_is_loopback, self.binds))
        return self.unprotected and reachable and not self.password


def _is_loopback(address: str) -> bool:
    address = address.removeprefix("-")  # Redis: "-" marks an address that may be missing
    try:
        return address == "localhost" or ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _settings(pairs: Iterable[tuple[str, list[str]]], unprotected: bool) -> RedisSettings:
    """The settings in *pairs* of a name and its values. A later password replaces an earlier one, as in Redis."""
    binds, passwords = [], {}
    for name, values in pairs:
        if name == "bind":
            binds += [address for value in values for address in value.split()]
        elif name in _PASSWORDS:
            passwords[name] = any(values)
    return RedisSettings(tuple(binds), unprotected, any(passwords.values()))


def _from_flags(arguments: list[str], launcher: bool) -> RedisSettings:
    """``--name value value``: a value ends at the next flag, and what stands inside an argument is no flag."""
    pairs: list[tuple[str, list[str]]] = []
    for argument in arguments:
        if argument.startswith("--"):
            pairs.append((argument[2:].lower(), []))
        elif pairs:
            pairs[-1][1].append(argument)
    protection = [values for name, values in pairs if name == "protected-mode"]
    # the launcher puts what it is given behind its own flags, so a flag has the last word
    return _settings(pairs, protection[-1] != ["yes"] if protection else launcher)


def _from_configuration(text: str, launcher_reads_it: bool) -> RedisSettings:
    """A Redis configuration. The launcher reads it with protected mode off; one without a ``bind`` is no such file."""
    lines = [line.split(None, 1) for line in code_text(text, name="redis.conf").splitlines() if line.strip()]
    pairs = [(line[0].lower(), [_unquoted(line[1].strip())] if len(line) > 1 else []) for line in lines]
    unprotected = any(name == "protected-mode" and values != ["yes"] for name, values in pairs)
    return _settings(pairs, unprotected or launcher_reads_it and any(name == "bind" for name, _ in pairs))


def _unquoted(word: str) -> str:
    def plain(found: re.Match) -> str:
        if found["raw"] is not None:
            return found["raw"]
        if found["text"] is not None:
            return re.sub(r"\\([\"\\$`])", r"\1", found["text"].replace("\\\n", ""))
        return found["one"].strip("\n")

    return _QUOTING.sub(plain, word)


def _commands(text: str) -> Iterator[list[str]]:
    """The commands of a shell text, each as the list of its words."""
    words: list[str] = []
    for piece in _PIECE.finditer(text):
        if piece.lastgroup == "word":
            words.append(_unquoted(piece[0]))
        elif piece.lastgroup == "end" and words:
            yield words
            words = []
    if words:
        yield words


def _words(text: str) -> list[str]:
    return [word for command in _commands(text) for word in command]


def _flag_words(text: str) -> list[str]:
    """The flags in the value of a variable, which can be quoted as a whole."""
    words = _words(text)
    return _words(words[0]) if len(words) == 1 else words


def _is_redis_image(image: Any) -> bool:
    name = _DEFAULT.sub(r"\1", image).rpartition("/")[2] if isinstance(image, str) else ""
    return re.split("[:@]", name)[0] in _IMAGES


def _from_command(words: list[str], in_image: bool = False) -> Iterator[RedisSettings]:
    """Every Redis that one command starts, also one inside a quoted command (``sh -c "…"``)."""
    run = _from_container_run(words)
    if run is not None:
        yield from run
        return
    started = False
    for at, word in enumerate(words):
        yield from _from_word(word, in_image)
        if word.rpartition("=")[2].rpartition("/")[2] in _PROGRAMS and not re.search(r"\s", word):
            arguments, started = words[at + 1 :], True
            # started with a configuration file, the launcher is judged by that file
            is_launcher = word.endswith(LAUNCHER) and "".join(arguments[:1]).startswith("--")
            yield _from_flags(arguments, in_image or is_launcher)
    if not started and "--protected-mode" in words:
        yield _from_flags(words, launcher=False)  # whatever this starts, these are flags of Redis


def _from_word(word: str, in_image: bool) -> Iterator[RedisSettings]:
    """What one word holds: flags assigned to a variable, or commands of its own."""
    for found in _SUBSTITUTED.finditer(word):
        yield from _from_shell(found["new"] or found["old"] or "")
    word = _SUBSTITUTED.sub("value", word)
    assigned = _ASSIGNED.fullmatch(word)
    if assigned:
        yield _from_flags(_flag_words(assigned["flags"]), launcher=assigned["name"] == _ARGS_VARIABLE)
    elif re.search(r"\s", word):
        yield from _from_shell(word, in_image=in_image)


def _from_container_run(words: list[str]) -> Iterator[RedisSettings] | None:
    """``docker run`` with a Redis image, else None."""
    if not ({"docker", "podman"} & {word.rpartition("/")[2] for word in words} and {"run", "create"} & set(words)):
        return None
    for at, word in enumerate(words):
        if _is_redis_image(word) and words[at - 1] not in _NAMING_OPTIONS:
            given = " ".join(word.partition(f"{_ARGS_VARIABLE}=")[2] for word in words[:at])
            return _from_container(words[at + 1 :], given)
    return None


def _from_container(command: list[str], redis_args: str) -> Iterator[RedisSettings]:
    """A container of a Redis image: protected mode is off unless a flag of the command turns it on."""
    given = _from_flags(_flag_words(redis_args), launcher=False)
    started = list(_from_command(command, in_image=True)) or [_from_flags(command, launcher=True)]
    yield from (settings.also(given) for settings in started)


def _from_shell(text: str, launcher_reads_it: bool = False, in_image: bool = False) -> Iterator[RedisSettings]:
    for document in _HEREDOC.finditer(text):
        yield from _from_text(document["body"] + "\n", launcher_reads_it)
    for command in _commands(_HEREDOC.sub(lambda found: found["rest"], text)):
        yield from _from_command(command, in_image)


def _from_text(text: str, launcher_reads_it: bool) -> Iterator[RedisSettings]:
    """A text inside another file: a command, or with several lines also a configuration or a YAML file."""
    if text.startswith(f"{_ARGS_VARIABLE}=") and "\n" not in text.strip():
        yield _from_flags(_flag_words(text.partition("=")[2]), launcher=True)
        return
    yield from _from_shell(text, launcher_reads_it)
    if "\n" in text:
        yield _from_configuration(text, launcher_reads_it)
        try:
            documents = _documents(text)
        except yaml.YAMLError:
            return
        yield from _from_yaml([found for found in documents if isinstance(found, (dict, list))], launcher_reads_it)


def _documents(text: str) -> list:
    """The documents of a YAML text, every scalar as it is written: ``no`` stays ``no``. Tags are not looked at."""
    return list(yaml.load_all(text, Loader=yaml.BaseLoader))  # nosec B506  # builds only str, list and dict


def _from_yaml(node: Any, launcher_reads_it: bool) -> Iterator[RedisSettings]:
    if isinstance(node, dict):
        yield from _from_mapping(node, launcher_reads_it)
    elif isinstance(node, list) and any(isinstance(item, str) and item.startswith("--") for item in node):
        yield from _from_command([item for item in node if isinstance(item, str)])
    elif isinstance(node, list):
        for item in node:
            yield from _from_yaml(item, launcher_reads_it)
    elif isinstance(node, str):
        yield from _from_text(node, launcher_reads_it)


_COMMAND_KEYS = ("entrypoint", "command", "args")
_ENVIRONMENT_KEYS = ("environment", "env")


def _from_mapping(node: dict, launcher_reads_it: bool) -> Iterator[RedisSettings]:
    """One service, task or other mapping; what a container is made of is read together."""
    for merged in node["<<"] if isinstance(node.get("<<"), list) else [node.get("<<")]:
        node = {**merged, **node} if isinstance(merged, dict) else node
    parts = [node[key] for key in _COMMAND_KEYS if key in node]
    command = [word for part in parts for word in (_words(part) if isinstance(part, str) else part)]
    read: tuple[str, ...] = ()
    if any(str(key).endswith("image") and _is_redis_image(value) for key, value in node.items()):
        yield from _from_container([word for word in command if isinstance(word, str)], _redis_args(node))
        read = _COMMAND_KEYS + _ENVIRONMENT_KEYS
    elif len(parts) > 1 and all(isinstance(part, list) for part in parts):
        yield from _from_command([word for word in command if isinstance(word, str)])
        read = _COMMAND_KEYS
    elif isinstance(node.get(_ARGS_VARIABLE), str):
        yield _from_flags(_flag_words(node[_ARGS_VARIABLE]), launcher=True)
    for key, value in node.items():
        if key not in read and not key.startswith(("<<", "x-")):  # compose starts no `x-` block by itself
            yield from _from_yaml(value, launcher_reads_it)


def _redis_args(service: dict) -> str:
    """``REDIS_ARGS`` of a service, from an environment written as a mapping or as a list."""
    for environment in (service.get(key) for key in _ENVIRONMENT_KEYS):
        if isinstance(environment, dict):
            return str(environment.get(_ARGS_VARIABLE, ""))
        for item in environment if isinstance(environment, list) else ():
            if str(item).startswith(f"{_ARGS_VARIABLE}="):
                return str(item).partition("=")[2]
    return ""


def _without_jinja(text: str) -> str:
    """*text* as a plain file: both branches of a condition stay, and a password inside one is marked as uncertain."""
    text = text.replace("${#", "${")  # the length of a shell variable, no Jinja comment
    text = _EXPRESSION.sub(_what_it_names, blank_jinja_comments(text))
    kept, depth, end = [], 0, 0
    for tag in _TAG.finditer(text):
        kept.append(_marked(text[end : tag.start()], depth))
        depth = max(0, depth + {"if": 1, "endif": -1}.get(tag[1], 0))
        end = tag.end()
    return "".join([*kept, _marked(text[end:], depth)])


def _marked(text: str, depth: int) -> str:
    return _PASSWORD_WORD.sub(_MAYBE, text) if depth else text


def _what_it_names(expression: re.Match) -> str:
    named = _QUOTED_REDIS.search(expression[0])
    return named[1] if named else "unknown-value"


def _plain_text(text: str) -> bool:
    """For a YAML template no parser reads: it starts a Redis, and nowhere sets a password without a condition."""
    starts = re.search(rf"protected-mode\W+no\b|redis-(stack-)?server\W+--|{_ARGS_VARIABLE}|image:.*\bredis\b", text)
    return bool(starts) and not re.search(rf"(?<!{_MAYBE})\b({'|'.join(_PASSWORDS)})\W+\w", text)


def can_be_open(text: str, name: str) -> bool:
    """Whether *text*, read as the file *name*, can leave any Redis in it open to other machines."""
    if not re.search("redis|protected-mode", text, re.I):
        return False  # nothing below can be found in it, and parsing every playbook takes seconds
    plain_name = name.removesuffix(".j2")
    is_yaml = plain_name.endswith((".yml", ".yaml"))
    if is_yaml or plain_name != name:
        text = _without_jinja(text)
    launcher_reads_it = LAUNCHER in code_text(text, name=plain_name)
    if is_yaml:
        try:
            found = _from_yaml(_documents(text), launcher_reads_it)
        except yaml.YAMLError:
            return _plain_text(code_text(text, name=plain_name))
    elif plain_name.endswith(".sh"):
        found = _from_shell(text, launcher_reads_it)
    else:  # a configuration, of Redis or of the unit that starts it
        found = iter([_from_configuration(text, launcher_reads_it), *_from_shell(text)])
    return any(settings.can_be_open() for settings in found)
