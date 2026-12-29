# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""What a ``command:`` task with ``argv:`` installs with pip, for the guards that read ansible.

``argv:`` is a YAML list, or one Jinja expression building a list. Either way its words never hold the text
``pip install``, so a guard that searches a script for it reads no install at all there. A prefix such as
``timeout -k 30 1800`` changes nothing: the words are looked for wherever they stand.
"""

from __future__ import annotations

import re

#: ``some_dir ~ '/venv/bin/python'`` inside an expression, read as the path ``{{ some_dir }}/venv/bin/python``.
_JOINED = re.compile(r"([A-Za-z_][\w.]*)\s*~\s*'(/[^']*)'")
#: The options of ``pip install`` whose next word is their value, not a package.
_TAKES_VALUE = frozenset(
    "-r --requirement -c --constraint -i --index-url --extra-index-url --timeout -e --editable -f --find-links"
    " -t --target --cache-dir".split()
)


def argv_words(task_value: object) -> list[str]:
    """The words of a ``command:`` value's ``argv``; an expression stays one word, unquoted."""
    argv = task_value.get("argv") if isinstance(task_value, dict) else None
    if isinstance(argv, list):
        return [str(word) for word in argv]
    if not isinstance(argv, str):
        return []
    text = _JOINED.sub(lambda m: f"'{{{{ {m[1]} }}}}{m[2]}'", " ".join(argv.split()))
    return [_unquoted(word) for word in _split(text)]


def _split(text: str) -> list[str]:
    """An expression's list items: cut at each comma and ``+`` that is not inside quotes."""
    body = text.strip().removeprefix("{{").removesuffix("}}")
    return [part.strip() for part in re.findall(r"(?:'[^']*'|[^,+'])+", body) if part.strip()]


def _unquoted(word: str) -> str:
    """A string literal without its quotes and the list's brackets; any other item as it stands."""
    literal = word.strip(" []")
    return literal[1:-1] if len(literal) > 1 and literal[0] == literal[-1] == "'" else word


def argv_install(task_value: object) -> tuple[str, str | None, list[str]] | None:
    """``(venv, requirements file, package words)`` for a venv's ``pip install`` given as ``argv``.

    ``None`` when it installs nothing into a venv: no ``pip install``, an interpreter outside a ``bin/``
    directory, or ``--dry-run``. A package given by a variable is reported as ``templated``.
    """
    words = argv_words(task_value)
    for index, word in enumerate(words):
        module = word == "pip" and index >= 2 and words[index - 1] == "-m"
        if not (module or word.endswith("/bin/pip")) or words[index + 1 : index + 2] != ["install"]:
            continue
        program, rest = words[index - 2] if module else word, words[index + 2 :]
        if "/bin/" not in program or "--dry-run" in rest:
            return None
        manifest = next((rest[i + 1] for i, w in enumerate(rest[:-1]) if w in ("-r", "--requirement")), None)
        return program.rsplit("/bin/", 1)[0], manifest, _packages(rest)
    return None


def _packages(rest: list[str]) -> list[str]:
    """The words after ``install`` that are neither options nor an option's value."""
    names = [w for i, w in enumerate(rest) if not w.startswith("-") and (i == 0 or rest[i - 1] not in _TAKES_VALUE)]
    return [w if re.match(r"[A-Za-z0-9]", w) and "_" not in w.split("[")[0] else "templated" for w in names]
