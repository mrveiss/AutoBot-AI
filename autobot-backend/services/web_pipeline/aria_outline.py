# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Parser for the outline Playwright's ``aria_snapshot()`` returns (#23711).

The grammar is that of Playwright's own renderer. It is YAML-like, one entry per
line, two spaces of indent per level:

    - role "name" [flag] [attr=value]          a node
    - role "name": inline text                 a node holding only text
    - role:                                    a node whose entries follow, indented
    - text: some text                          a text leaf
    - /url: /path                              a property of the parent node

A whole key is single-quoted (``''`` escapes a quote) when YAML needs it, the
name is a JSON string, and a value is double-quoted when YAML needs it.

A line outside this grammar raises :class:`AriaOutlineError`. Skipping it would
hand the caller a partial tree that looks like the whole page.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple


@dataclass
class AccessibilityNode:
    """A single node in the accessibility tree (#1967)."""

    role: str
    name: str = ""
    value: str | None = None
    description: str | None = None
    checked: bool | str | None = None  # "mixed" for a partly checked box
    disabled: bool | None = None
    expanded: bool | None = None
    focused: bool | None = None
    level: int | None = None
    multiselectable: bool | None = None
    required: bool | None = None
    selected: bool | None = None
    children: List["AccessibilityNode"] = field(default_factory=list)
    # Raw properties that do not map to first-class fields
    properties: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a plain nested dict."""
        out: Dict[str, Any] = {"role": self.role, "name": self.name}
        for attr in (
            "value",
            "description",
            "checked",
            "disabled",
            "expanded",
            "focused",
            "level",
            "multiselectable",
            "required",
            "selected",
        ):
            val = getattr(self, attr)
            if val is not None:
                out[attr] = val
        if self.properties:
            out["properties"] = self.properties
        if self.children:
            out["children"] = [c.to_dict() for c in self.children]
        return out


class AriaOutlineError(ValueError):
    """An outline line this parser cannot read."""


_ENTRY = re.compile(r"(?P<indent>(?:  )*)- (?P<body>\S.*)")
_KEY = re.compile(r'(?P<role>[A-Za-z][\w-]*)(?: (?P<name>"(?:[^"\\]|\\.)*"))?(?P<attrs>(?: \[[^\]]*\])*)')
_QUOTED_KEY = re.compile(r"'(?P<key>(?:[^']|'')*)'")
_PROPERTY = re.compile(r"/(?P<name>[\w-]+): (?P<value>.*)")
_ATTR = re.compile(r"\[(?P<name>[\w-]+)(?:=(?P<value>[^\]]*))?\]")
_DOUBLE_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{2}|.)")
_ESCAPES = {"\\": "\\", '"': '"', "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_TYPED_FLAGS = frozenset({"checked", "disabled", "expanded", "required", "selected"})
# Roles whose text is what the control holds, not a child of it.
_VALUE_ROLES = frozenset({"textbox", "searchbox", "combobox", "slider", "spinbutton"})


def parse_aria_outline(outline: str, name: str = "") -> AccessibilityNode:
    """Parse *outline* under a ``WebArea`` root called *name*.

    Raises:
        AriaOutlineError: a line is outside the grammar above.
    """
    stack = [AccessibilityNode(role="WebArea", name=name)]
    # split("\n"), not splitlines(): names may carry raw U+2028 / U+0085.
    for number, line in enumerate(outline.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            _add_line(stack, line)
        except ValueError as exc:
            raise AriaOutlineError(f"unreadable ARIA outline line {number}: {exc}") from exc
    _fold_values(stack[0])
    return stack[0]


def _fold_values(node: AccessibilityNode) -> None:
    """Move a control's lone ``text`` child into its ``value``.

    A property such as ``/placeholder`` pushes the value off the key line and
    onto a ``- text:`` entry, so it is only known once the node is complete.
    """
    lone_text = len(node.children) == 1 and node.children[0].role == "text"
    if lone_text and node.role in _VALUE_ROLES and node.value is None:
        node.value = node.children.pop().name
    for child in node.children:
        _fold_values(child)


def _add_line(stack: List[AccessibilityNode], line: str) -> None:
    """Attach one outline line to the open node at its depth (``stack[depth]``)."""
    entry = _ENTRY.fullmatch(line)
    if entry is None:
        raise AriaOutlineError("not a list entry")
    depth = len(entry["indent"]) // 2
    if depth >= len(stack):
        raise AriaOutlineError("indented past its parent")
    del stack[depth + 1 :]
    body = entry["body"]
    if not body.startswith("/"):
        node = _parse_node(body)
        stack[depth].children.append(node)
        stack.append(node)
        return
    prop = _PROPERTY.fullmatch(body)
    if prop is None or depth == 0:
        raise AriaOutlineError("property without a node or a value")
    stack[depth].properties[prop["name"]] = _scalar(prop["value"])


def _split_key(body: str) -> Tuple[re.Match, str]:
    """Split an entry into its matched key and what follows it."""
    if body.startswith("'"):
        quoted = _QUOTED_KEY.match(body)
        key = _KEY.fullmatch(quoted["key"].replace("''", "'")) if quoted else None
        rest = body[quoted.end() :] if quoted else ""
    else:
        key = _KEY.match(body)
        rest = body[key.end() :] if key else ""
    if key is None or not (rest in ("", ":") or rest.startswith(": ")):
        raise AriaOutlineError("unreadable role, name or attributes")
    return key, rest


def _parse_node(body: str) -> AccessibilityNode:
    """Build a node from an entry's key and optional inline text."""
    key, rest = _split_key(body)
    node = AccessibilityNode(role=key["role"], name=json.loads(key["name"]) if key["name"] else "")
    for attr in _ATTR.finditer(key["attrs"]):
        _set_attribute(node, attr["name"], attr["value"])
    if not rest.startswith(": "):
        return node
    text = _scalar(rest[2:])
    if node.role == "text":
        node.name = text
    elif node.role in _VALUE_ROLES:
        node.value = text
    elif text:
        node.children.append(AccessibilityNode(role="text", name=text))
    return node


def _set_attribute(node: AccessibilityNode, name: str, value: str | None) -> None:
    """Store one ``[name]`` or ``[name=value]`` bracket on *node*."""
    if name == "level":
        node.level = int(value or "")
    elif name in _TYPED_FLAGS:
        setattr(node, name, True if value is None else value)
    else:
        node.properties[name] = True if value is None else value


def _scalar(raw: str) -> str:
    """Decode a plain or double-quoted outline value."""
    if not raw.startswith('"'):
        return raw
    if not _DOUBLE_QUOTED.fullmatch(raw):
        raise AriaOutlineError("unterminated quoted value")
    return _ESCAPE.sub(_unescape, raw[1:-1])


def _unescape(match: re.Match) -> str:
    """Decode one backslash escape of a double-quoted value."""
    code = match[1]
    if len(code) == 3:
        return chr(int(code[1:], 16))
    if code not in _ESCAPES:
        raise AriaOutlineError("unknown escape in quoted value")
    return _ESCAPES[code]
