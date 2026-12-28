# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Published OpenAPI specs must not carry the Rust regex end anchor.

pydantic >= 2.12 emits ``\\z`` in JSON Schema for a ``Field(pattern=...)`` the
author wrote with ``$``. JSON Schema's regex dialect is ECMA-262, which has no
``\\z`` — so consumers do not reject the spec, they misread it:

    JS   /^(hour|day)\\z/.test("hour")  -> False   the valid value fails
    JS   /^(hour|day)\\z/.test("hourz") -> True    an invalid value passes
    Py   re.match(r"^(hour|day)\\z", …) -> re.error: bad escape \\z   (3.10-3.12)
    Py   re.match(r"^(hour|day)\\z", "hour\\n") -> None                (3.14)

All measured. Validation is inverted for every JS client and, on the
interpreters that reject ``\\z``, impossible for every Python one — from a spec
that looks fine in review. Newer interpreters accept ``\\z`` as a synonym of
``\\Z``, so there the Python half stops raising and starts silently disagreeing
with the ``$`` the author wrote instead; see
``test_rust_anchor_is_genuinely_unusable_in_python``. The normalisation is
required either way, and the guard that enforces it never compiles a pattern.

Surfaced by `verify-generated-types-slm` failing on a PR that touched no schema:
the committed spec had ``$`` and a fresh dump produced ``\\z``, so CI reported
"generated types are stale". Regenerating would have made CI green by publishing
the broken contract. Normalising at the dump instead keeps the artifact portable
and the check meaningful.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from autobot_shared.openapi_schema import normalize_pattern_anchors, pattern_defects, publishable_spec

_REPO = Path(__file__).resolve().parents[2]
#: The three codegen dump paths; the spec they write is git-ignored (#22745), so the dump is the guard.
_DUMP_PATHS = ("autobot-slm-backend/scripts/dump_openapi.py", "scripts/audit_api_wiring.py")


def test_trailing_rust_anchor_becomes_dollar():
    assert normalize_pattern_anchors({"pattern": "^(hour|day)\\z"}) == {"pattern": "^(hour|day)$"}


def test_nested_and_listed_schemas_are_reached():
    spec = {
        "components": {
            "schemas": {
                "A": {"properties": {"x": {"pattern": "^a\\z"}}},
                "B": {"anyOf": [{"pattern": "^b\\z"}, {"pattern": "^c$"}]},
            }
        }
    }
    out = normalize_pattern_anchors(spec)
    assert out["components"]["schemas"]["A"]["properties"]["x"]["pattern"] == "^a$"
    assert [s["pattern"] for s in out["components"]["schemas"]["B"]["anyOf"]] == ["^b$", "^c$"]


def test_already_normalized_patterns_are_untouched():
    """Idempotence matters: CI regenerates and diffs, so a second pass must be a no-op."""
    spec = {"pattern": "^(hour|day)$"}
    assert normalize_pattern_anchors(normalize_pattern_anchors(spec)) == spec


def test_non_pattern_keys_and_values_are_untouched():
    spec = {"description": "ends with \\z", "default": 10, "enum": ["a\\z"]}
    assert normalize_pattern_anchors(spec) == spec


def test_a_literal_backslash_z_mid_pattern_survives():
    """Only a trailing anchor is rewritten — pydantic never emits one elsewhere.

    Rewriting a mid-pattern occurrence would corrupt a pattern that genuinely
    means a literal backslash followed by ``z``.
    """
    spec = {"pattern": "^a\\zb$"}
    assert normalize_pattern_anchors(spec) == spec


def test_a_rust_anchor_that_survives_normalisation_refuses_the_dump():
    """The published artifact is judged where it is produced: the spec is no longer committed (#22745).

    ``normalize_pattern_anchors`` rewrites only a trailing anchor, so the check runs on the normalised
    output. A ``\\z`` it could not fix, planted after normalisation, is reported rather than published.
    """
    assert pattern_defects({"a": {"pattern": "^(hour|day)\\z"}}) == [
        "$.a.pattern: '^(hour|day)\\\\z' ends in the Rust anchor \\z"
    ]
    assert publishable_spec({"a": {"pattern": "^(hour|day)\\z"}}) == {"a": {"pattern": "^(hour|day)$"}}


def test_an_uncompilable_pattern_refuses_the_dump():
    """A pattern no consumer can compile is not a constraint, it is a landmine."""
    spec = {"components": {"schemas": {"X": {"properties": {"y": {"type": "string", "pattern": "^(open"}}}}}}
    with pytest.raises(ValueError, match=r"components\.schemas\.X\.properties\.y\.pattern.*does not compile"):
        publishable_spec(spec)


def test_a_pattern_key_inside_caller_data_is_not_judged_as_a_constraint():
    """A ``default``/``example`` value or ``x-*`` extension holding ``{"pattern": "["}`` is data (#22742 review)."""
    spec = {
        "schemas": {
            "S": {
                "default": {"pattern": "["},
                "example": {"pattern": "^(a\\z"},
                "x-meta": {"pattern": "("},
                "properties": {"p": {"type": "string", "pattern": "^ok$"}},
            }
        }
    }
    assert pattern_defects(spec) == []
    assert publishable_spec(spec)["schemas"]["S"]["default"] == {"pattern": "["}  # data passes through unchanged


@pytest.mark.parametrize("name", ["default", "example", "examples", "enum", "const", "x-trace"])
def test_a_property_named_like_an_opaque_keyword_is_still_a_schema(name):
    """Under ``properties`` the key is a NAME: its uncompilable ``pattern`` is a real constraint (#22742 review)."""
    spec = {"schemas": {"S": {"properties": {name: {"type": "string", "pattern": "["}}}}}
    defects = pattern_defects(spec)
    assert len(defects) == 1 and f"properties.{name}.pattern" in defects[0]
    with pytest.raises(ValueError):
        publishable_spec(spec)


def test_a_clean_spec_is_published_with_its_patterns_intact():
    spec = {"paths": {"/a": {"get": {"summary": "prose", "parameters": [{"schema": {"pattern": "^[a-z]+$"}}]}}}}
    assert publishable_spec(spec) == {"paths": {"/a": {"get": {"parameters": [{"schema": {"pattern": "^[a-z]+$"}}]}}}}
    assert pattern_defects(spec) == []


def test_both_dump_paths_normalize():
    """CI regenerates via audit_api_wiring.py and diffs against dump_openapi.py output.

    If only one normalises, every PR touching the SLM backend is reported as
    having stale generated types — which is exactly how this was found.
    """
    counts = {
        script: (_REPO / script).read_text(encoding="utf-8").count("publishable_spec(app.openapi())")
        for script in _DUMP_PATHS
    }
    # dump_openapi.py dumps the SLM app; audit_api_wiring.py dumps both apps (dump_openapi, dump_slm_openapi).
    assert counts == {"autobot-slm-backend/scripts/dump_openapi.py": 1, "scripts/audit_api_wiring.py": 2}, (
        f"every codegen dump must publish through publishable_spec, so all three produce byte-identical, "
        f"pattern-checked specs (#22745): {counts}"
    )


def test_rust_anchor_is_genuinely_unusable_in_python():
    """Pins the premise, so nobody 'simplifies' this away as cosmetic.

    The premise outlived the assertion that expressed it (#13551). This used to
    require ``re.compile`` to raise, which was true when written and stopped
    being true: newer interpreters accept ``\\z`` as a synonym of ``\\Z``
    (measured here: 3.10, 3.11 and 3.12 raise; 3.14 compiles). The contract is
    still broken on those interpreters, just silently — ``$`` also matches
    before a trailing newline and ``\\z`` never does, so a value the schema
    author meant to accept is rejected instead.

    Asserted behaviourally rather than by version, because the exact boundary
    cannot be pinned from the interpreters available here and a wrong constant
    would re-break this the same way. Whichever branch the interpreter takes,
    the statement is the same and always load-bearing: a Rust ``\\z`` anchor
    never behaves like the ``$`` it replaced.

    ``normalize_pattern_anchors`` itself is unaffected — it is a string-level
    ``endswith`` rewrite that never compiles the pattern — and the guard that
    actually keeps ``\\z`` out of the published spec is
    ``test_committed_slm_spec_carries_no_rust_anchor``, which scans the
    artifact directly. Neither depends on ``re`` rejecting anything.
    """
    try:
        rust_anchored = re.compile("^(hour|day)\\z")
    except re.error:
        rust_anchored = None

    intended = re.compile("^(hour|day)$")
    assert intended.match("hour\n") is not None, "premise: the `$` the author wrote accepts a trailing newline"

    assert rust_anchored is None or rust_anchored.match("hour\n") is None, (
        "a Rust `\\z` anchor must never behave like the `$` it replaced: it either "
        "fails to compile, or compiles and rejects a value `$` accepts. If it ever "
        "matches identically, re-derive why this spec is normalised at all."
    )


def test_node_reads_the_rust_anchor_as_a_literal_z():
    """The JS half of the premise — silent, which is why it matters more."""
    node = subprocess.run(["node", "--version"], capture_output=True)
    if node.returncode != 0:
        pytest.skip("node not available")

    script = 'const r=/^(hour|day)\\z/;console.log(r.test("hour"),r.test("hourz"))'
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "false true", (
        "expected the valid value to fail and the invalid one to pass; got " + out.stdout.strip()
    )
