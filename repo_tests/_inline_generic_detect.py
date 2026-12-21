# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which `api.get<T>(...)` generics assert an unchecked shape (#18798).

`frontend_api_contract_ratchet_test` used to count every `api.get<T>` call, so typing the call from
the generated contract left the count unchanged and only deleting the generic lowered it: it
measured "a generic is present" rather than "an unchecked shape is asserted".

A generic is TRACEABLE, and not counted, when its type argument is built only from names bound to the
generated contract in the same file: an import from `generated/api` (`components`, `paths`,
`operations`, or any type exported there), or a `type Alias = <traceable>` in the file, optionally
wrapped in a standard utility type (`Array`, `Partial`, ...). Everything else is counted, including
an inline object literal, `Record<...>`, `unknown`, a locally declared interface, and a type imported
from anywhere else: a shape that cannot be traced to the contract here fails closed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from tools.lint._comment_syntax import code_text, strip_html_comments

#: The call sites: `api.get<`, `apiClient.call<`... up to the opening angle bracket. A bare
#: `api.get<T>(...)` is an assertion TypeScript cannot check (#14062, #13993); counted apart from hand-typed
#: interfaces because the fix is different: import the generated contract instead.
INLINE_GENERIC_RE = re.compile(r"\b\w*[aA]pi\w*\.(?:get|post|put|patch|delete|call)\s*<")
_GENERATED_IMPORT = re.compile(r"""import\s+(?:type\s+)?\{([^}]*)\}\s+from\s+['"][^'"]*generated/api['"]""")
#: `type A = <target>`; the target runs to the `;`, and across a newline when the line ends in an operator or
#: opener (`| & < , ? : { ( [`, trailing blanks allowed) or the next one starts with `|`/`&`, so a continued
#: `| { extra: string }` is part of it and an alias is never cut short into looking traceable (#18798 review).
_ALIAS = re.compile(
    r"^[ \t]*(?:export\s+)?type\s+(\w+)\s*=\s*((?:[|&<,?:{(\[][ \t]*\n|[^;\n]|\n(?=\s*[|&]))+)", re.MULTILINE
)
_IDENT = re.compile(r"[A-Za-z_]\w*")
_STRING = re.compile(r"""'[^']*'|"[^"]*"|`[^`]*`""")
#: Standard utility types and literals that carry a traceable type without naming a shape of their own.
_WRAPPERS = frozenset(
    {"Array", "ReadonlyArray", "Partial", "Required", "Readonly", "NonNullable", "Promise", "Pick", "Omit"}
    | {"null", "undefined"}
)


def _imported_generated_names(text: str) -> set[str]:
    """Local names bound by an import from the generated contract (`type X as Y` binds `Y`)."""
    names: set[str] = set()
    for match in _GENERATED_IMPORT.finditer(text):
        for item in match.group(1).split(","):
            words = item.replace("type ", " ", 1).split()
            if words:
                names.add(words[-1])
    return names


def is_traceable(argument: str, names: set[str]) -> bool:
    """Whether *argument* is made only of generated names and wrappers, with at least one generated name."""
    bare = _STRING.sub("", argument)
    if "{" in bare or "(" in bare:
        return False
    idents = set(_IDENT.findall(bare))
    return bool(idents & names) and idents <= names | _WRAPPERS


def generated_names(text: str) -> set[str]:
    """Imported contract names plus every same-file alias that resolves to them, to a fixed point."""
    names = _imported_generated_names(text)
    aliases = _ALIAS.findall(text)
    changed = True
    while changed:
        changed = False
        for alias, target in aliases:
            if alias not in names and is_traceable(target, names):
                names.add(alias)
                changed = True
    return names


def generic_argument(text: str, start: int) -> str | None:
    """The text between the `<` just before *start* and its matching `>`, or None when unbalanced."""
    depth, quote = 1, ""
    for index in range(start, len(text)):
        char = text[index]
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"`":
            quote = char
        elif char == "<":
            depth += 1
        elif char == ">" and text[index - 1] != "=":
            depth -= 1
            if depth == 0:
                return text[start:index]
    return None


def untraceable_generic_count(text: str, call: re.Pattern[str]) -> int:
    """Calls matched by *call* (which ends at the opening `<`) whose type argument is not traceable."""
    names = generated_names(text)
    count = 0
    for match in call.finditer(text):
        argument = generic_argument(text, match.end())
        count += argument is None or not is_traceable(argument, names)
    return count


def inline_generic_count(paths: Iterable[Path]) -> int:
    """Unverified response-shape assertions at the call site, counted in code only (#15771, #18798).

    Prose that explains a removal must not count, so comments are stripped first (shared stripper,
    #17941; a `.vue` file's HTML comments first, since the code stripper does not know them).
    """
    total = 0
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        text = strip_html_comments(text) if path.suffix == ".vue" else text
        total += untraceable_generic_count(code_text(text, name=path.name, strip_trailing=True), INLINE_GENERIC_RE)
    return total
