# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which backend routes a main-app component calls, and which components it renders (#17812).

A component's calls are the ones in its own file plus the ones made by the functions it uses from the TypeScript
modules it imports, followed from function to function. A whole module is never charged to a component that uses one
function of it: ``useBrowserAutomation`` and its like hold calls for several screens.

Read as text. A path put together in a way this cannot follow is a call nobody knows about, so a caller of this module
treats "no answer" as no answer and never as an open route.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from typing import NamedTuple

from repo_tests._admin_gates import ANY_VERB
from repo_tests._unconnected_common import Tree

from tools.lint._comment_syntax import SCRIPT_ELEMENT_FLAGS, SCRIPT_OR_STYLE_ELEMENT, code_text, strip_html_comments

SOURCE = "autobot-frontend/src"

#: Modules every component reaches whatever it does: the clients, the signed-in user, the router, the translations.
_SHARED = re.compile(r"/(?:utils/(?:ApiClient|fetchWithAuth|debugUtils)|stores/useUserStore|i18n/|router/|plugins/)")
_ELEMENT = re.compile(SCRIPT_OR_STYLE_ELEMENT, SCRIPT_ELEMENT_FLAGS)
_IMPORT = re.compile(r"import\s+(type\s+)?([^;'\"]*?)\s*from\s*['\"]([^'\"]+)['\"]")
#: ``export { a, b as c } from './x'`` and ``export * from './x'``: a barrel hands on what another module holds.
_RE_EXPORT = re.compile(r"^export\s+(\*(?:\s+as\s+\w+)?|\{[^}]*\})\s*from\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
#: The main client. It is skipped as a module, so its named methods are read once and matched at their call sites.
_API_CLIENT = f"{SOURCE}/utils/ApiClient.ts"
_LAZY_IMPORT = re.compile(r"import\(\s*['\"]([^'\"]+)['\"]\s*\)")
_WORD = re.compile(r"\w+")

#: A template literal (with one level of nested braces or templates) or a string.
_LITERAL = r"`(?:[^`$]|\$(?!\{)|\$\{(?:[^{}`]|`[^`]*`|\{[^{}]*\})*\})*`|'[^'\n]*'|\"[^\"\n]*\""
#: A path argument: a literal, or a constant's name.
_ARGUMENT = rf"({_LITERAL}|[\w.]+(?:\(\))?)"
_ANY_LITERAL = re.compile(_LITERAL)
_CALL = re.compile(
    r"(?<![\w$])(?:[\w$]+\??\.)*?[\w$]*\.(?P<method>get|post|put|patch|delete|call|callRaw|rawRequest"
    r"|request|getContract|uploadFile|upload)\s*(?:<[^()]*?>)?\s*\(\s*"
    r"(?:['\"](?P<named>get|post|put|patch|delete)['\"]\s*,\s*)?"
    rf"(?P<path>{_ARGUMENT})|\b(?:fetchWithAuth|fetch)\s*\(\s*(?P<fetched>{_ARGUMENT})",
    re.DOTALL,
)
_PATH_OPTION = re.compile(rf"\b(?:path|url|endpoint)\s*:\s*(?:\(\)\s*=>\s*)?(?P<path>{_ARGUMENT})")
_METHOD_OPTION = re.compile(r"method\s*:\s*['\"](\w+)")
#: How far from the path an options object may name its method.
_OPTION_WINDOW = 260
_VERB_OF = {"uploadFile": "POST", "upload": "POST", "getContract": "GET", "call": "GET", "callRaw": "GET"}

_BASE_CONSTANT = re.compile(
    r"(?:const|let)\s+(\w+)\s*(?::[^=\n]+)?=\s*(?:\(\)\s*(?::\s*string\s*)?=>\s*)?[`'\"]((?:/api|\$\{)[^`'\"\n]*)[`'\"]"
)
_KNOWN_BASES = {
    "${location.origin}": "",
    "${getApiBase()}": "/api",
    "${getBackendUrl()}": "",
    "${backendUrl}": "",
}
_LEADING_VALUE = re.compile(r"^\$\{(\w+)(?:\(\))?\}")
#: Constants may be built from constants; no chain in the tree is longer.
_BASE_DEPTH = 4

_STRING = re.compile(r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`", re.DOTALL)
#: Where a named piece of a module may begin: a function, a method, a ``const``, an object's member.
_BEGINS = re.compile(
    r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s+(?P<function>\w+)"
    r"|^(?P<indent>[ \t]*)(?:export\s+)?(?:const|let)\s+(?P<const>\w+)"
    r"|^[ \t]+(?P<member>\w+)\s*:"
    r"|^[ \t]+(?:(?:async|public|private|protected|static|override)\s+)*(?P<method>\w+)\s*(?:<[^()\n]*>)?\s*(?=\()",
    re.MULTILINE,
)
_ARROW_START = re.compile(r"\s*(?:async\s*)?(?:<[^()\n]*>\s*)?(?:(?=\()|\w+\s*(?==>))")
#: ``wrap(async () => ...)`` and ``defineStore('name', () => ...)``: the wrapped function is the value's own code.
_WRAPPED = re.compile(r"\s*[\w.]+(?:<[^()\n]*>)?\(\s*(?:\w+\s*,\s*)?\s*(?:async\s*)?(?:\(|\w+\s*=>)")
#: ``return { load, save: store }``: what a composable offers. Offered is not used, so only the reader's names count.
_RETURNED = re.compile(r"\breturn\s*(?=\{)")
_OFFERED = re.compile(r"(?<=[{,])\s*(?:(\w+)\s*:\s*)?(\w+)\s*(?=[,}])")
_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "return", "function"})


class Request(NamedTuple):
    """One backend call: the verb and the path with its values still as ``${...}``."""

    verb: str
    path: str


class _Module(NamedTuple):
    """One file cut into its functions: the calls each makes and the names each mentions."""

    calls: dict[str, set[Request]]
    mentions: dict[str, set[str]]


class _Function(NamedTuple):
    name: str
    start: int
    end: int


def without_strings(text: str) -> str:
    """*text* at the same length with every string blanked, so a bracket in a string closes nothing."""
    return _STRING.sub(lambda m: " " * len(m.group(0)), text)


def bracket_pairs(masked: str) -> list[tuple[int, int, str]]:
    """``(start, end, opening bracket)`` of every bracket pair, by where it starts."""
    found, open_at = [], []
    for at, char in enumerate(masked):
        if char in "{[(":
            open_at.append(at)
        elif char in "}])" and open_at:
            start = open_at.pop()
            found.append((start, at + 1, masked[start]))
    return sorted(found)


def _next_at_top(masked: str, closes: dict[int, int], at: int, wanted: str) -> int | None:
    """Where *wanted* (``{``, ``=`` or ``=>``) stands after *at* in the same signature, or ``None`` if it ends first.

    A signature ends at ``;``, at a closing bracket, and at a line break outside ``<...>``. A brace that belongs to a
    type (``Promise<{ id: string }>``, ``: { id: string }``) is stepped over.
    """
    angles = 0
    while at < len(masked):
        char = masked[at]
        if char == "=" and wanted[0] == "=" and (masked[at : at + 2] == "=>") == (wanted == "=>") and not angles:
            return at
        if char == "{" and wanted == "{" and not angles and masked[:at].rstrip()[-1:] not in tuple(":|&"):
            return at
        if char in ";)}]" or (char == "\n" and not angles):
            return None
        angles += (char == "<") - (char == ">" and masked[at - 1] != "=")
        at = closes.get(at, at + 1)
    return None


def _arrow_body(masked: str, closes: dict[int, int], at: int) -> int | None:
    """Where the body of the arrow function starting at *at* begins; ``None`` when there is no arrow function."""
    start = _ARROW_START.match(masked, at)
    if not start:
        return None
    arrow = _next_at_top(masked, closes, closes.get(start.end(), start.end()), "=>")
    return None if arrow is None else arrow + len("=>")


def _end_of_value(masked: str, closes: dict[int, int], at: int) -> int:
    """Where the expression after *at* ends: a line break that no ``.``, ``?`` or ``:`` line continues, or a bracket."""
    at += len(masked[at:]) - len(masked[at:].lstrip())
    while at < len(masked) and masked[at] not in "}])":
        if masked[at] == "\n" and masked[at:].lstrip()[:1] not in tuple(".?:&|"):
            break
        at = closes.get(at, at + 1)
    return at


def _end_of(match: re.Match[str], masked: str, closes: dict[int, int]) -> int | None:
    """Where the named piece beginning at *match* ends; ``None`` when it is no piece of its own."""
    if match.group("function") or match.group("method"):
        parameters = masked.find("(", match.end())
        body = _next_at_top(masked, closes, closes.get(parameters, len(masked)), "{")
        return None if body is None else closes.get(body, len(masked))
    if match.group("member"):
        body = _arrow_body(masked, closes, match.end())
        return None if body is None else _end_of_value(masked, closes, body)
    equals = _next_at_top(masked, closes, match.end(), "=")
    if equals is None:
        return None
    body = _arrow_body(masked, closes, equals + 1)
    if body is None and match.group("indent") and not _WRAPPED.match(masked, equals + 1):
        return None  # a local value is part of the function it stands in
    return _end_of_value(masked, closes, body or equals + 1)


def _functions(text: str, masked: str) -> list[_Function]:
    """Every named piece of a module with the text it spans, nested ones too; a module-level value is one."""
    closes = {start: end for start, end, _ in bracket_pairs(masked)}
    found = []
    for match in _BEGINS.finditer(masked):
        name = next(match.group(kind) for kind in ("function", "const", "member", "method") if match.group(kind))
        end = None if name in _KEYWORDS else _end_of(match, masked, closes)
        if end is not None:
            found.append(_Function(name, match.start(), end))
    return found


def _own_text(text: str, function: _Function, functions: list[_Function]) -> str:
    """The text of *function* without the functions written inside it."""
    own, last = [], function.start
    for inner in functions:
        if last <= inner.start and function.start < inner.start and inner.end <= function.end:
            own.append(text[last : inner.start])
            last = inner.end
    return "".join([*own, text[last : function.end]])


def _mentions(own: str) -> tuple[set[str], dict[str, str]]:
    """``(names the text uses, {offered name: the local name behind it})``, the offered names not being uses."""
    offered: dict[str, str] = {}
    for match in _RETURNED.finditer(own):
        closing = next((e for s, e, _ in bracket_pairs(without_strings(own[match.end() :])) if s == 0), 0)
        listed = own[match.end() : match.end() + closing]
        offered |= {key or name: name for key, name in _OFFERED.findall(listed)}
        own = own.replace(listed, _OFFERED.sub(lambda m: " " * len(m.group(0)), listed))
    return set(_WORD.findall(own)), {key: name for key, name in offered.items() if key != name}


def _resolved(argument: str, constants: dict[str, str]) -> str | None:
    """The ``/api/...`` path *argument* stands for, or ``None``."""
    text = argument.strip()
    if text[0] in "`'\"":
        text = text[1:-1]
    elif re.fullmatch(r"\w+(?:\(\))?", text):
        text = "${" + text.removesuffix("()") + "}"
    else:
        return None
    for _ in range(_BASE_DEPTH):
        for known, value in _KNOWN_BASES.items():
            text = text.replace(known, value)
        text = _LEADING_VALUE.sub(lambda m: constants.get(m.group(1), m.group(0)), text)
    return text if text.startswith("/api/") else None


def _requests_in(region: str, constants: dict[str, str]) -> set[Request]:
    """The backend calls written in *region*."""
    found = set()
    for match in _CALL.finditer(region):
        method = match.group("method")
        verb = match.group("named") or _VERB_OF.get(method or "", method or "")
        if method in (None, "rawRequest", "request"):
            option = _METHOD_OPTION.search(region, match.end(), match.end() + _OPTION_WINDOW)
            verb = option.group(1) if option else "GET"
        found.add((verb, match.group("path") or match.group("fetched")))
    for match in _PATH_OPTION.finditer(region):
        nearby = (max(0, match.start() - _OPTION_WINDOW), match.end() + _OPTION_WINDOW)
        option = _METHOD_OPTION.search(region, *nearby)
        found.add((option.group(1) if option else "GET", match.group("path")))
    seen = {argument for _, argument in found}
    # A path handed to a helper first (``api.get(withSourceId(`...`))``): the call is real, its verb is not in reach.
    found |= {(ANY_VERB, literal) for literal in _ANY_LITERAL.findall(region) if literal not in seen}
    paths = ((verb, _resolved(argument, constants)) for verb, argument in found)
    return {Request(verb.upper(), path) for verb, path in paths if path}


class VueCallGraph:
    """The components and modules under the main app's ``src``, read once each."""

    def __init__(self, tree: Tree) -> None:
        self._tree = tree
        self._known = frozenset(tree.paths)
        self._texts: dict[str, str] = {}
        self._modules: dict[str, _Module] = {}
        self._imports: dict[str, list[tuple[str, set[str]]]] = {}
        self._requests: dict[str, frozenset[Request]] = {}

    def text(self, rel: str) -> str:
        """*rel* without comments; a component also without its styles."""
        if rel not in self._texts:
            source = self._tree.text(rel)
            if rel.endswith(".vue"):
                source = _ELEMENT.sub(lambda m: "" if m.group("elem_tag").lower() == "style" else m.group(0), source)
                source = strip_html_comments(source)
            self._texts[rel] = code_text(source, name=rel, strip_trailing=True)
        return self._texts[rel]

    def resolve(self, spec: str, importer: str) -> str | None:
        """The file an import names, or ``None`` for a package or a file that is not tracked."""
        if spec.startswith("@/"):
            base = f"{SOURCE}/{spec[2:]}"
        elif spec.startswith("."):
            base = posixpath.normpath(f"{posixpath.dirname(importer)}/{spec}")
        else:
            return None
        return next(
            (c for c in (base, f"{base}.ts", f"{base}.vue", f"{base}.js", f"{base}/index.ts") if c in self._known), None
        )

    def imports(self, rel: str) -> list[tuple[str, set[str]]]:
        """``(file, names taken from it)``; type-only imports left out, a lazy import takes no names."""
        if rel not in self._imports:
            found = []
            for only_types, clause, spec in _IMPORT.findall(self.text(rel)):
                names = set(_WORD.findall(re.sub(r"\btype\s+\w+", "", clause))) - {"as", "default"}
                found.append(("" if only_types else spec, names))
            found += [(spec, set()) for spec in _LAZY_IMPORT.findall(self.text(rel))]
            files = ((self.resolve(spec, rel), names) for spec, names in found)
            direct = [(file, names) for file, names in files if file]
            self._imports[rel] = direct + [far for file, names in direct for far in self._behind(file, names, {rel})]
        return self._imports[rel]

    def _behind(self, rel: str, names: set[str], seen: set[str]) -> list[tuple[str, set[str]]]:
        """``(file, names)`` behind a barrel: what *rel* re-exports of *names*, each under both of its names."""
        if rel in seen or not rel.endswith(".ts"):
            return []
        seen.add(rel)
        found = []
        for clause, spec in _RE_EXPORT.findall(self.text(rel)):
            listed = [part.split() for part in clause.strip("{}").split(",") if part.strip()]
            taken = set(names) if clause.startswith("*") else {w for p in listed if p[-1] in names for w in p}
            file = self.resolve(spec, rel) if taken - {"as", "default", "type"} else None
            if file:
                found += [(file, taken - {"as", "type"}), *self._behind(file, taken, seen)]
        return found

    def rendered_by(self, rel: str) -> list[str]:
        """*rel* and every component below it, each once."""
        seen, waiting = [], [rel]
        while waiting:
            current = waiting.pop()
            if current not in seen:
                seen.append(current)
                waiting += [file for file, _ in self.imports(current) if file.endswith(".vue")]
        return seen

    def _module(self, rel: str) -> _Module:
        if rel not in self._modules:
            text = self.text(rel)
            constants = dict(_BASE_CONSTANT.findall(text))
            functions = _functions(text, without_strings(text))
            calls, mentions = defaultdict(set), defaultdict(set)
            for function in [_Function("", 0, len(text)), *functions]:
                own = _own_text(text, function, functions)
                calls[function.name] |= _requests_in(own, constants) | self._named_calls(rel, text, own)
                used, offered = _mentions(own)
                mentions[function.name] |= used - {function.name}
                for key, name in offered.items():
                    mentions[key].add(name)
            self._modules[rel] = _Module(calls, mentions)
        return self._modules[rel]

    def _named_calls(self, rel: str, text: str, region: str) -> set[Request]:
        """Calls made through a named method of the main client, such as ``apiClient.saveSettings(...)``."""
        if rel == _API_CLIENT or "ApiClient" not in text or _API_CLIENT not in self._known:
            return set()
        methods = {name: calls for name, calls in self._module(_API_CLIENT).calls.items() if name and calls}
        used = re.findall(r"\b(?:apiClient|ApiClient|api|client)\??\.(\w+)\s*\(", region)
        return set().union(*(methods[name] for name in used if name in methods))

    def _used(self, rel: str, names: frozenset[str], seen: set[tuple[str, frozenset[str]]]) -> set[Request]:
        """Calls made by the functions *names* of module *rel*, and by what those use here and in other modules."""
        if (rel, names) in seen:
            return set()
        seen.add((rel, names))
        calls, mentions = self._module(rel)
        reached, waiting = set(), [name for name in mentions if name in names]
        while waiting:
            current = waiting.pop()
            if current not in reached:
                reached.add(current)
                waiting += [name for name in mentions[current] if name in mentions]
        found = set().union(*(calls[name] for name in reached if name))
        words = set().union(*(mentions[name] for name in reached))
        return found | self._from_modules(rel, words, seen)

    def _from_modules(self, rel: str, words: set[str], seen: set[tuple[str, frozenset[str]]]) -> set[Request]:
        """Calls in the modules *rel* imports something from that *words* mention.

        All of *words* count there, not the imported names alone: ``repository.load()`` imports ``repository`` and
        names the method ``load``.
        """
        found: set[Request] = set()
        for file, names in self.imports(rel):
            if file.endswith(".ts") and not _SHARED.search(file) and names & words:
                found |= self._used(file, frozenset(words | names), seen)
        return found

    def requests(self, rel: str) -> frozenset[Request]:
        """Every backend call component *rel* makes itself, its child components' calls not included."""
        if rel not in self._requests:
            own = set().union(*self._module(rel).calls.values())
            words = set(_WORD.findall(self.text(rel)))
            self._requests[rel] = frozenset(own | self._from_modules(rel, words, set()))
        return self._requests[rel]
