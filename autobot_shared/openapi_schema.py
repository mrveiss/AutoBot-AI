# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Normalisation applied to every OpenAPI spec this repo publishes.

Both backends dump `app.openapi()` to a checked-in spec that the frontends
generate types from, and CI regenerates the same spec to prove the committed one
is fresh. Anything pydantic changes about its JSON-Schema output therefore lands
directly in a published contract — which is how `\\z` got there.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

__all__ = ["normalize_pattern_anchors", "pattern_defects", "publishable_spec", "strip_prose"]

#: pydantic >= 2.12 emits the Rust-regex end anchor for a `Field(pattern=...)`
#: that was authored with `$`.
_RUST_END_ANCHOR = "\\z"


def normalize_pattern_anchors(node: Any) -> Any:
    """Rewrite the Rust end anchor back to `$` in JSON-Schema ``pattern`` values.

    JSON Schema's regex dialect is ECMA-262, which has no ``\\z``. Consumers do
    not reject it — they misread it, which is worse:

        JS   /^(hour|day)\\z/.test("hour")  -> false     (the valid value fails)
        JS   /^(hour|day)\\z/.test("hourz") -> true      (an invalid value passes)
        Py   re.match(r"^(hour|day)\\z", …) -> re.error  (3.10-3.12)
        Py   re.match(r"^(hour|day)\\z", "hour\\n") -> None   (3.14; `$` matches)

    Newer interpreters accept ``\\z`` as a synonym of ``\\Z``, so on those the
    Python breakage turns silent rather than disappearing (#13551). This rewrite
    is a string comparison and never compiles the pattern, so it is unaffected
    by which interpreter runs it.

    So a spec carrying it silently inverts validation for every JS client and
    breaks every Python one. Field authors write ``$``; this restores what they
    wrote, at the one point where the spec becomes a published artifact.

    Only a *trailing* anchor is rewritten. A ``\\z`` anywhere else is not
    something pydantic produces, and rewriting it would corrupt a pattern that
    genuinely means a literal backslash followed by ``z``.
    """
    if isinstance(node, dict):
        return {
            key: (
                value[: -len(_RUST_END_ANCHOR)] + "$"
                if key == "pattern" and isinstance(value, str) and value.endswith(_RUST_END_ANCHOR)
                else normalize_pattern_anchors(value)
            )
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [normalize_pattern_anchors(item) for item in node]
    return node


#: Prose keywords: route docstrings and field descriptions land here, and a prose-only backend edit
#: must not regenerate the committed ``api.ts`` (#22742).
_PROSE_KEYS = frozenset({"description", "summary"})

#: Keywords whose value maps NAMES (properties, paths, status codes, ...) to schemas. The names are
#: data, never prose: a property literally called ``description`` must survive.
_NAMED_MAPS = frozenset(
    {
        "properties",
        "patternProperties",
        "paths",
        "schemas",
        "responses",
        "content",
        "headers",
        "parameters",
        "requestBodies",
        "securitySchemes",
        "callbacks",
        "links",
        "encoding",
        "mapping",
        "$defs",
        "definitions",
        "dependentSchemas",
    }
)

#: Keywords holding caller data (a default or example may itself have a ``description`` key). Every
#: ``x-*`` OpenAPI extension is opaque vendor data too, see ``_strip_value``.
_OPAQUE_KEYS = frozenset({"default", "example", "examples", "enum", "const"})


def _strip_value(key: str, value: Any) -> Any:
    """Strip prose below one keyword, honouring the name-map, opaque-data and ``x-*`` extension keywords."""
    if key in _OPAQUE_KEYS or key.startswith("x-"):
        return value
    if key in _NAMED_MAPS and isinstance(value, dict):
        return {name: strip_prose(child) for name, child in value.items()}
    return strip_prose(value)


def strip_prose(node: Any) -> Any:
    """Drop string-valued ``description`` and ``summary`` keywords from an OpenAPI spec (#22742).

    Applied only to the dumps that ``openapi-typescript`` reads (``dump_openapi`` and ``dump_slm_openapi`` in
    ``scripts/audit_api_wiring.py``, and ``autobot-slm-backend/scripts/dump_openapi.py``; #22745), never to the
    live ``/openapi.json``. Property, path and schema names, ``default``/``example`` data and every non-prose
    keyword are left untouched.
    """
    if isinstance(node, list):
        return [strip_prose(item) for item in node]
    if not isinstance(node, dict):
        return node
    return {
        key: _strip_value(key, value)
        for key, value in node.items()
        if not (key in _PROSE_KEYS and isinstance(value, str))
    }


def iter_patterns(node: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    """Yield ``(json_path, pattern)`` for every string-valued ``pattern`` schema keyword in *node*.

    Caller data under the ``default``/``example``/``enum``/``const`` keywords and every ``x-*`` extension is
    opaque (the ``strip_prose`` rule): a ``{"pattern": ...}`` inside a default value is data, not a constraint.
    Under a named map (``properties`` and the rest of ``_NAMED_MAPS``) the keys are names, not keywords, so each
    child is walked as a schema: a property called ``example`` or ``default`` is still judged.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _OPAQUE_KEYS or key.startswith("x-"):
                continue
            if key == "pattern" and isinstance(value, str):
                yield f"{path}.{key}", value
            elif key in _NAMED_MAPS and isinstance(value, dict):
                for name, child in value.items():
                    yield from iter_patterns(child, f"{path}.{key}.{name}")
            else:
                yield from iter_patterns(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from iter_patterns(item, f"{path}[{index}]")


def pattern_defects(spec: Any) -> list[str]:
    """Every ``pattern`` a consumer would misread: a Rust ``\\z`` end anchor, or one Python cannot compile."""
    defects = []
    for path, value in iter_patterns(spec):
        if value.endswith(_RUST_END_ANCHOR):
            defects.append(f"{path}: {value!r} ends in the Rust anchor \\z")
            continue
        try:
            re.compile(value)
        except re.error as exc:
            defects.append(f"{path}: {value!r} does not compile ({exc})")
    return defects


def publishable_spec(spec: Any) -> Any:
    """*spec* as every codegen dump publishes it: anchors normalised, prose stripped, patterns checked.

    The one composition all three dump paths use (``dump_openapi`` and ``dump_slm_openapi`` in
    ``scripts/audit_api_wiring.py``, ``autobot-slm-backend/scripts/dump_openapi.py``). The spec is no longer
    committed (#22745), so the dump is where its patterns are judged: a defect refuses the dump, and the
    generated-types gate that dumps on every PR fails with it.
    """
    published = strip_prose(normalize_pattern_anchors(spec))
    defects = pattern_defects(published)
    if defects:
        raise ValueError("the OpenAPI spec publishes patterns no consumer reads correctly:\n  " + "\n  ".join(defects))
    return published
