# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The admin-only surfaces of the main app: what an ordinary user is refused, and so what belongs elsewhere (#17812).

A surface is admin-only when an ordinary user gets nothing from it but refusals. Three rules find them:

* ``route``: every route record that shows the screen requires an administrator, itself or through a parent record.
* ``panel``: a component of the preferences screen, which everybody may open, calls the backend and every call with a
  known route requires an administrator.
* ``backend``: the router lets everybody open the screen, or no route shows it yet, but every call with a known route,
  of the screen, its components and the screens shown inside it, requires an administrator.

One call an ordinary user may make clears a panel or a screen: a personal view may read a platform value, and a screen
with something in it for everybody stays. The backend's own gate decides that, never a file name. The rule, the
measurement behind it and its limits are in ``docs/developer/SLM_MAIN_APP_BOUNDARY.md``.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from typing import NamedTuple

from repo_tests._admin_gates import ANY_VERB, AdminGates
from repo_tests._unconnected_common import Tree
from repo_tests._vue_call_graph import SOURCE, Request, VueCallGraph, bracket_pairs, without_strings

VIEWS = f"{SOURCE}/views"
ROUTER = f"{SOURCE}/router"
#: The route record of the screen that holds each user's own settings.
PREFERENCES_ROUTE = "preferences"

_ADMIN_FLAG = re.compile(r"\badmin:\s*true\b")
_PATH_KEY = re.compile(r"\bpath\s*:")
_COMPONENT = re.compile(
    r"\bcomponent:\s*(?:defineAsyncComponent\(\s*)?"
    r"(?:(?:async\s*)?\(\)\s*=>\s*(?:await\s+)?import\(\s*['\"]([^'\"]+)['\"]|(\w+))"
)
#: A record that names a component in any way; ``component: { ... }`` is an object written in place, no screen.
_HAS_COMPONENT = re.compile(r"\bcomponents\b|\bcomponent\b(?!\s*:\s*\{)(?=\s*[:,}\n])")
_CHILDREN = re.compile(r"\bchildren:\s*(?:(\w+)\s*(\()?|\[([^\]]*)\])")
_SPREAD = re.compile(r"\.\.\.(\w+)")
#: ``...makeRoutes(...)``: records that only running the code would show.
_BUILT_BY_A_CALL = re.compile(r"\.\.\.\w+\s*\(")
_META_NAME = re.compile(r"\bmeta:\s*(\w+)")
_NAME_KEY = re.compile(r"\bname:\s*['\"]([^'\"]+)['\"]")
_DECLARATION = re.compile(r"^(?:export\s+)?(?:const\s+(\w+)[^=\n]*=|function\s+(\w+))", re.MULTILINE)


class Record(NamedTuple):
    """One route record with a component: its name, the component, whether it requires an administrator."""

    name: str
    component: str
    admin: bool
    inside: tuple[str, ...]  # the components of the records around it, outermost first


class _Span(NamedTuple):
    """One object literal that has a ``path``: where it stands and its own text, the records inside it cut out."""

    file: str
    start: int
    end: int
    own: str


def _innermost(pairs: list[tuple[int, int, str]], at: int) -> tuple[int, int, str] | None:
    """The bracket pair directly around position *at*."""
    for pair in reversed(pairs[: bisect_right(pairs, (at,))]):
        if pair[1] > at:
            return pair
    return None


def _spans(file: str, text: str) -> list[_Span]:
    masked = without_strings(text)
    pairs = bracket_pairs(masked)
    around = (_innermost(pairs, match.start()) for match in _PATH_KEY.finditer(masked))
    bounds = sorted({pair[:2] for pair in around if pair and pair[2] == "{"})
    spans = []
    for start, end in bounds:
        own, last = "", start
        for inner_start, inner_end in bounds:
            if start < inner_start and inner_end < end and inner_start >= last:
                own, last = own + text[last:inner_start], inner_end
        spans.append(_Span(file, start, end, own + text[last:end]))
    return spans


def _declarations(text: str) -> dict[str, tuple[int, int]]:
    """Where each module-level ``const`` stands: to the next one, which is exact enough to look inside it."""
    starts = [(match.start(), match.group(1) or match.group(2)) for match in _DECLARATION.finditer(text)]
    ends = [at for at, _ in starts[1:]] + [len(text)]
    return {name: (start, end) for (start, name), end in zip(starts, ends)}


def _child_lists(span: _Span) -> tuple[list[str], bool]:
    """The names of the lists ``children:`` of *span* takes, and whether one of them is built by a call."""
    names, built = [], False
    for name, call, listed in _CHILDREN.findall(span.own):
        names += [name] if name else _SPREAD.findall(listed)
        built = built or bool(call)
    return names, built


class _Routes:
    """The route tables of the main app, read from ``src/router``. ``unread``: what could not be read."""

    def __init__(self, tree: Tree, graph: VueCallGraph) -> None:
        self._graph = graph
        self.unread: set[str] = set()
        self._spans: list[_Span] = []
        self._lists: dict[str, tuple[str, int, int]] = {}
        self._admin_names: dict[str, set[str]] = {}
        self._known_names: dict[str, set[str]] = {}
        for file in tree.select(".ts", under=(ROUTER,)):
            self._read(file)

    def _read(self, file: str) -> None:
        text = self._graph.text(file)
        spans = _spans(file, text)
        self._spans += spans
        declared = _declarations(text)
        self._lists |= {name: (file, *where) for name, where in declared.items()}
        # A helper that builds the meta of an admin record, such as ``adminMeta('title')``, here or imported.
        admin = self._admin_declarations(file)
        known = set(declared)
        for other, names in self._graph.imports(file):
            admin |= names & self._admin_declarations(other)
            known |= names
        self._admin_names[file], self._known_names[file] = admin, known
        if _BUILT_BY_A_CALL.search(without_strings(text)):
            self.unread.add(f"{_short(file)}: records built by a call")

    def _admin_declarations(self, file: str) -> set[str]:
        """The names *file* declares whose value says ``admin: true`` and holds no record."""
        text = self._graph.text(file)
        spans = _spans(file, text)
        return {
            name
            for name, (a, b) in _declarations(text).items()
            if _ADMIN_FLAG.search(text[a:b]) and not any(a <= span.start < b for span in spans)
        }

    def _around(self, span: _Span) -> list[_Span]:
        """The records *span* is a child of, outermost first; a list named by ``children:`` counts as written there."""
        chain = [s for s in self._spans if s.file == span.file and s.start < span.start and span.end < s.end]
        outermost = chain[0] if chain else span
        for name, (file, start, end) in self._lists.items():
            if file == outermost.file and start <= outermost.start < end:
                holders = [s for s in self._spans if name in _child_lists(s)[0] and s != outermost]
                return [*(h for holder in holders for h in [*self._around(holder), holder]), *chain]
        return chain

    def _component(self, span: _Span) -> str | None:
        match = _COMPONENT.search(span.own)
        if not match:
            return None
        if match.group(1):
            return self._graph.resolve(match.group(1), span.file)
        named = [f for f, names in self._graph.imports(span.file) if match.group(2) in names]
        return next((f for f in named if f.endswith(".vue")), named[0] if named else None)  # past a barrel

    def _requires_admin(self, span: _Span) -> bool:
        called = (re.search(rf"\b{name}\b", span.own) for name in self._admin_names[span.file])
        return bool(_ADMIN_FLAG.search(span.own)) or any(called)

    def _check(self, span: _Span, component: str | None) -> None:
        """Record what of *span* cannot be read, so that it fails instead of passing as an open or an absent screen."""
        where = f"{_short(span.file)}: {' '.join(span.own.split())[:60]}"
        if _HAS_COMPONENT.search(without_strings(span.own)) and not (component or "").endswith(".vue"):
            self.unread.add(f"{where} (component)")
        lists, built = _child_lists(span)
        if built or any(name not in self._lists for name in lists):
            self.unread.add(f"{where} (children)")
        if any(name not in self._known_names[span.file] for name in _META_NAME.findall(span.own)):
            self.unread.add(f"{where} (meta)")

    def records(self) -> list[Record]:
        found = []
        for span in self._spans:
            component = self._component(span)
            self._check(span, component)
            if component and component.endswith(".vue"):
                around = self._around(span)
                name = _NAME_KEY.search(span.own)
                found.append(
                    Record(
                        name.group(1) if name else "",
                        component,
                        any(self._requires_admin(s) for s in [*around, span]),
                        tuple(c for c in map(self._component, around) if c),
                    )
                )
        return found


class AdminOnlySurfaces:
    """``found``: ``{surface: the rule that found it}`` for one tree."""

    def __init__(self, tree: Tree) -> None:
        self.gates = AdminGates(tree)
        self.graph = VueCallGraph(tree)
        routes = _Routes(tree, self.graph)
        self.records = routes.records()
        self.unread_records = routes.unread
        self._views = tree.select(".vue", under=(VIEWS,))
        self.found = self._by_route() | self._by_panel() | self._by_backend()

    def screens(self) -> list[str]:
        """Every component under ``views`` and every component a route record shows."""
        return sorted({*self._views, *(record.component for record in self.records)})

    def unread(self, components: list[str]) -> set[Request]:
        """Calls of *components* that match no known route; a bare path with no verb is left out, often just a base."""
        calls = {call for component in components for call in self.graph.requests(component)}
        return {c for c in calls if c.verb != ANY_VERB and self.gates.requires_admin(*c) is None}

    def refused_to_everyone_else(self, components: list[str]) -> bool:
        """Whether *components* call the backend and every call with a known route requires an administrator."""
        calls = {call for component in components for call in self.graph.requests(component)}
        answers = {self.gates.requires_admin(*call) for call in calls} - {None}
        return answers == {True}

    def _admin_screens(self) -> set[str]:
        verdicts = defaultdict(list)
        for record in self.records:
            verdicts[record.component].append(record.admin)
        return {component for component, admin in verdicts.items() if all(admin)}

    def _by_route(self) -> dict[str, str]:
        return {_short(component): "route" for component in self._admin_screens()}

    def panels(self) -> list[tuple[str, str]]:
        """``(screen, component)`` for every component of the preferences screen."""
        screens = {record.component for record in self.records if record.name == PREFERENCES_ROUTE}
        return [(screen, part) for screen in sorted(screens) for part in sorted(self.graph.rendered_by(screen))]

    def _by_panel(self) -> dict[str, str]:
        return {
            f"{_short(screen)}#{_short(part)}": "panel"
            for screen, part in self.panels()
            if part != screen and self.refused_to_everyone_else([part])
        }

    def _by_backend(self) -> dict[str, str]:
        shown_inside = defaultdict(set)
        for record in self.records:
            for frame in record.inside:
                shown_inside[frame].add(record.component)
        found = {}
        for screen in set(self.screens()) - self._admin_screens():
            parts = {part for top in [screen, *shown_inside[screen]] for part in self.graph.rendered_by(top)}
            if self.refused_to_everyone_else(sorted(parts)):
                found[_short(screen)] = "backend"
        return found


def _short(rel: str) -> str:
    return rel.removeprefix(f"{SOURCE}/")
