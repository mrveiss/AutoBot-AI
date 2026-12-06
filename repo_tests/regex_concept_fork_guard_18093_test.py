#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18093 AC 5 — regex literals compared by CONCEPT, not by name or by text.

The duplication guard counts identical clones, so six forked regex concepts scored zero
clone lines. `check_symbol_forks.py` matches symbol NAMES, so two patterns for one
concept under different names never cluster. Neither could see any of this.

Grouping by concept is not a tidier version of the same check — it found a live defect
before this guard was even written. The two endpoint normalisers sat side by side only
once sorted by concept: one is a list named `_DYNAMIC_SEGMENT_PATTERNS`, the other two
inline `re.sub` calls, and the second ran its numeric substitution first so a uuid in a
path was never collapsed at all (fixed in `autobot_shared/endpoint_normalization.py`).

What this guard CANNOT see, stated rather than implied:

* Patterns built with an f-string. `autobot_shared/git_refs.py` composes its rule from
  `REF_CHARS`, so it is an `ast.JoinedStr` and no literal sweep reaches it. That is why
  there is no `git-revision` concept below: a guard that reported "0 found" for it would
  be reporting on its own blindness. `autobot_shared/git_refs_test.py` covers that
  concept by behaviour instead.
* Patterns held in a constant and passed to `re` indirectly.
* Anything outside Python — the frontend's TypeScript has its own copies.

So a clean run here means "no LITERAL fork of these three concepts", which is narrower
than "no fork".
"""

from __future__ import annotations

import ast
import functools
import re

import pytest
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

#: `re` entry points whose first positional argument is a pattern.
_RE_FUNCS = frozenset({"compile", "match", "search", "sub", "fullmatch", "findall", "split", "subn"})


class Concept:
    """One regex concept: how to recognise it, and where it is allowed to live."""

    def __init__(
        self,
        name: str,
        recognizer: str,
        canonical: dict[str, str],
        allowed: dict[str, str],
        matches: tuple[str, ...] = (),
        rejects: tuple[str, ...] = (),
    ):
        self.name = name
        self.recognizer = re.compile(recognizer)
        self.canonical = canonical
        self.allowed = allowed
        #: Synthetic pattern literals this recognizer must match, and must not. The
        #: negative half is the one that matters: a recognizer that matches every
        #: pattern makes the tree-wide fork test fail in some unrelated file, with
        #: nothing pointing at the recognizer as the cause.
        self.matches = matches
        self.rejects = rejects

    @property
    def permitted(self) -> set[str]:
        return set(self.canonical) | set(self.allowed)


# The canonical's separator since #21891: `[^\w<mark ranges as \UXXXXXXXX>]`, alone or as `(?:_|...)+`.
_MARK_KEEPING_SEPARATOR = r"^(?:\(\?:_\|)?\[\^\\w(?:\\U[0-9a-f]{8}(?:-\\U[0-9a-f]{8})?)+\](?:\))?\+$"

CONCEPTS = (
    Concept(
        "ansi-escape",
        r"\\x1[bB]|\\033",
        canonical={
            "autobot-backend/utils/encoding_utils.py": (
                "owns the six ESC-introduced patterns; `strip_ansi_escapes` is the safe "
                "entry point and `strip_ansi_codes` composes it for raw terminal output"
            )
        },
        allowed={
            "pipeline-scripts/check_gating_precommit_hooks.py": ("standalone CI tool; cannot import the backend"),
            "scripts/duplication_gate.py": "standalone CI tool; cannot import the backend",
        },
        matches=(r"\x1b\[[0-9;]*m", r"\033\[[0-9;]*m", r"[\x1B\x9B]"),
        # `\\x1B` is deliberately NOT here: a doubled backslash still contains this
        # concept's text, so the recognizer is right to match it. That literal is the
        # dead no-op pattern pinned in `ansi_strip_consolidation_18093_test.py`.
        rejects=(r"\[0-9;]*m", r"\[[0-9;]*m", r"ESC\[0m", r"[0-9;]*m"),
    ),
    Concept(
        "frontmatter-fence",
        r"^\^?-{3}(?:\[| |\\s|\\r|\\n|\$)",
        canonical={
            "autobot_shared/frontmatter.py": ("the one parser; replaced four incompatible variants across seven sites")
        },
        allowed={
            "autobot-backend/chat_workflow/models.py": (
                "NOT front matter: matches a `---`-delimited CRITICAL MULTI-STEP block " "inside a prompt template"
            ),
            "autobot-backend/code_intelligence/doc_generation/markdown_generator.py": (
                "NOT front matter: `_MD_HR_RE`, a horizontal rule, beside `_MD_H1_RE`, "
                "`_MD_BOLD_RE` and `_MD_LIST_ITEM_RE`"
            ),
        },
        matches=(r"^---\s*$", r"^---\r?\n", r"---[ \t]*\r?", r"^---$"),
        rejects=(r"-{2}", r"--", r"^-+$", r"^\*\*\*$", r"^===$"),
    ),
    Concept(
        "uuid",
        r"\[0-9a-f\]\{8\}-\[0-9a-f\]\{4\}",
        canonical={
            "autobot-backend/utils/validators.py": "validates a uuid; anchored, used by `validate_uuid`",
            "autobot_shared/endpoint_normalization.py": (
                "COLLAPSES a uuid inside a path to a placeholder; unanchored on purpose, "
                "a different concept from validating one"
            ),
        },
        allowed={},
        matches=(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            r"^[0-9a-f]{8}-[0-9a-f]{4}",
        ),
        rejects=(r"[0-9a-f]{8}", r"[0-9]{4}-[0-9]{2}", r"[0-9a-fA-F]{32}", r"[a-z]{8}-[a-z]{4}"),
    ),
    Concept(
        "word-tokenizer",
        # A bare `\\W` / `[\\W_]` run: the separator pattern of "lowercase and split into words".
        r"^(?:\\W|\[\\W_\])\+$|^\\b\\w\+\\b$|" + _MARK_KEEPING_SEPARATOR,
        # `autobot_shared/text_tokens.py` is the one tokenizer, but since #21891 it builds its
        # pattern with an f-string (marks kept inside the word), so it holds no literal for the
        # recognizer to find; `test_the_word_tokenizer_canonical_is_pinned` pins it instead.
        canonical={},
        allowed={},
        matches=(
            r"[\W_]+",
            r"\W+",
            r"\b\w+\b",
            r"(?:_|[^\w\U00000300-\U0000036f])+",
            r"[^\w\U00000300]+",
        ),
        # Near neighbours: a different separator class, a positive word class, and the
        # sanitiser shape that the other concept owns.
        # `\b\w+\b|[^\w\s]` is `training/data_loader.Tokenizer` -- a case-preserving code
        # tokenizer that also emits punctuation tokens to build a vocabulary; not word extraction.
        rejects=(
            r"\s+",
            r"\w+",
            r"[\w_]+",
            r"[^a-z0-9]+",
            r"[\W_]",
            r"[\W_]+x",
            r"\b\w+\b|[^\w\s]",
            r"\bword\b",
            r"[^\w]+",
            r"[^\w\s]+",
        ),
    ),
    Concept(
        "char-sanitizer-class",
        # A pattern that is NOTHING but a negated alphanumeric/word class (`[^a-z0-9]+`,
        # `[^\\w-]`, `[^A-Za-z0-9._@+-]`) or a bare `\\W` run: "everything that is not
        # safe". That shape is how a slug / Redis key / filename / tag sanitizer is
        # written, and each variation (allowed set, replacement, collapse, case, cap)
        # is a keyword of `autobot_shared.slug.sanitize_token`, not a new regex.
        r"^(?:\[\^[^\]]*(?:a-z|A-Z|0-9|\\w)[^\]]*\]|\\W|\[\\W_?\])[+*]?$",
        # The helper builds its pattern with an f-string, so it holds no literal for the
        # recognizer to find; the allowlist below keeps this concept non-vacuous instead.
        canonical={},
        allowed={
            "autobot-backend/knowledge/rag_benchmarks.py": (
                "a benchmark: `test_text_preprocessing_benchmark` exists to time THIS regex.sub, "
                "so routing it through the helper would change what is measured"
            ),
            "autobot-backend/voice_processing/language_detection.py": (
                "`.split()` into filename tokens -- tokenising, not sanitising; no output string is built"
            ),
            "repo_tests/_ui_literal_rederive.py": (
                "a measurement, not a sanitiser: `_outside_class` strips the characters the #12732 regex "
                "re-derivation cannot match only to ask whether the REST of a literal would have matched, "
                "so a parser/regex difference is explained by position rather than waved through; no "
                "output string is built or shown (#12732)"
            ),
            "autobot-slm-backend/api/setup_wizard.py": (
                '`_sanitize_ansible_name` fits `sanitize_token(allowed="a-zA-Z0-9_", replacement="_", '
                "collapse=False)` exactly, but touching the file trips two hooks on code this change does not "
                "own: 3 pre-existing blocking reads inside `async def` (#7444) and the 130-line "
                "`_run_provisioning_task` (#620). Migrate it together with those"
            ),
            "autobot-slm-frontend/scripts/extract-i18n.py": (
                "standalone Node-project tool script; does not import the Python packages"
            ),
        },
        matches=(
            r"[^a-z0-9]+",
            r"[^\w-]",
            r"[^A-Za-z0-9._@+-]+",
            r"[^a-zA-Z0-9_:.-]",
            r"\W+",
            r"[\W_]+",
        ),
        # Near neighbours that are different concepts: negated classes with no
        # alphanumeric/word member (parsing, not sanitising) and positive classes.
        rejects=(r"[^\s]", r"[^)]*\)", r'[^"]*', r"[a-z0-9]+", r"\d+", r"[^\]]+", r"[^/]+/", r"[^a-z0-9]+x"),
    ),
)


@functools.lru_cache(maxsize=1)
def _tracked_python_files() -> tuple[str, ...]:
    # #15926: `tracked_paths` is the one git enumerator -- it builds the pathspec and
    # raises on an empty result, so a guard cannot report clean having enumerated
    # nothing. Three new guards of mine each re-ran `git ls-files` directly, which is
    # what `one_git_enumeration_15926_test` counts and refuses to let grow.
    return tuple(tracked_paths(repo_root(), "*.py"))


def _is_test(rel: str) -> bool:
    return is_test_filename(rel, include_js=False, include_conftest=False) or "/tests/" in rel


@functools.lru_cache(maxsize=1)
def _regex_literals() -> tuple[tuple[str, int, str], tuple[int, ...]]:
    """Every `re.<func>("literal", ...)` in non-test Python, plus a parse census.

    The census is returned so a test can assert the sweep actually read the tree -- an
    empty result and a tree it could not parse look identical otherwise.
    """
    root = repo_root()
    found: list[tuple[str, int, str]] = []
    parsed = 0
    skipped = 0
    for rel in _tracked_python_files():
        try:
            tree = parse_cache.parse((root / rel).read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            skipped += 1
            continue
        parsed += 1
        if _is_test(rel):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr in _RE_FUNCS):
                continue
            if not (isinstance(func.value, ast.Name) and func.value.id == "re"):
                continue
            if not node.args:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.append((rel, node.lineno, first.value))
    return tuple(found), (parsed, skipped)


def test_the_sweep_actually_read_the_tree() -> None:
    """An empty sweep satisfies every assertion below by looking at nothing."""
    literals, (parsed, skipped) = _regex_literals()
    assert parsed > 3000, f"only {parsed} files parsed"
    assert skipped < 20, f"{skipped} files failed to parse — the sweep is partly blind"
    assert len(literals) > 300, f"only {len(literals)} regex literals found"


@pytest.mark.parametrize("concept", CONCEPTS, ids=lambda c: c.name)
def test_each_concept_recognises_its_own_canonical(concept: Concept) -> None:
    """A recognizer that matches nothing would pass the fork test vacuously."""
    literals, _ = _regex_literals()
    matched = {rel for rel, _, pat in literals if concept.recognizer.search(pat)}
    missing = set(concept.canonical) - matched
    assert not missing, (
        f"#18093: the {concept.name} recognizer no longer matches its canonical "
        f"{sorted(missing)} — the recognizer is broken, not the tree, and the fork test "
        "below would pass while seeing nothing."
    )


@pytest.mark.parametrize("concept", CONCEPTS, ids=lambda c: c.name)
def test_each_concept_recognizer_has_a_contrast_pair(concept: Concept) -> None:
    """Every recognizer must match its own concept AND reject a near neighbour.

    `test_each_concept_recognises_its_own_canonical` proves only that a recognizer CAN
    match. A recognizer that matches every pattern literal also passes it, and then
    `test_no_new_fork_of_a_consolidated_concept` fails in some unrelated file with
    nothing naming the recognizer as the cause. These synthetic literals localise it.
    """
    assert concept.matches, f"{concept.name}: no positive fixture — add one"
    assert concept.rejects, f"{concept.name}: no negative fixture — a recognizer needs a contrast pair"
    for pattern in concept.matches:
        assert concept.recognizer.search(pattern), f"{concept.name}: must match {pattern!r} and does not"
    for pattern in concept.rejects:
        assert not concept.recognizer.search(pattern), (
            f"{concept.name}: must reject {pattern!r} and matches it — the recognizer is too broad, "
            "so every fork finding it produces is suspect"
        )


@pytest.mark.parametrize("concept", CONCEPTS, ids=lambda c: c.name)
def test_no_new_fork_of_a_consolidated_concept(concept: Concept) -> None:
    literals, _ = _regex_literals()
    offenders = sorted(
        f"{rel}:{lineno}"
        for rel, lineno, pat in literals
        if concept.recognizer.search(pat) and rel not in concept.permitted
    )
    assert not offenders, (
        f"#18093: a new {concept.name} pattern was written outside its canonical home: "
        f"{offenders}. Canonical: {sorted(concept.canonical)}. If this is a genuinely "
        "different concept, add it to that concept's `allowed` with the reason — "
        "`_MD_HR_RE` is the example of a real one."
    )


@pytest.mark.parametrize("concept", CONCEPTS, ids=lambda c: c.name)
def test_every_allowlist_entry_still_matches_the_concept(concept: Concept) -> None:
    """An entry stranded by a refactor exempts a path nobody is using any more."""
    literals, _ = _regex_literals()
    matched = {rel for rel, _, pat in literals if concept.recognizer.search(pat)}
    stale = sorted(set(concept.allowed) - matched)
    assert not stale, (
        f"#18093: {concept.name} allowlist entries no longer hold a pattern of that "
        f"concept: {stale}. Remove them — an exemption whose subject is gone silently "
        "widens the guard."
    )


@pytest.mark.parametrize("concept", CONCEPTS, ids=lambda c: c.name)
def test_every_permitted_path_exists(concept: Concept) -> None:
    tracked = set(_tracked_python_files())
    missing = sorted(p for p in concept.permitted if p not in tracked)
    assert not missing, f"#18093: {concept.name} names paths that are not tracked files: {missing}"


def test_the_sanitizer_concept_is_not_vacuous() -> None:
    """With no canonical literal, the allowlist is what proves the recognizer sees the tree.

    And the helper every migrated site calls must still exist with the keywords the
    sites pass; `utils/slug_equivalence_18093_test.py` pins each site against its old
    output.
    """
    concept = next(c for c in CONCEPTS if c.name == "char-sanitizer-class")
    literals, _ = _regex_literals()
    seen = {rel for rel, _, pat in literals if concept.recognizer.search(pat)}
    assert seen == set(concept.allowed), f"sanitizer literals: {sorted(seen)} vs allowed {sorted(concept.allowed)}"
    source = (repo_root() / "autobot_shared/slug.py").read_text(encoding="utf-8")
    assert "def sanitize_token(" in source


def test_the_word_tokenizer_canonical_is_pinned() -> None:
    """The canonical builds its pattern with an f-string, so the literal sweep cannot see it.

    Pin that it is still the one home (defines the entry points, composes the pattern) and
    that no literal separator pattern crept in beside it, so a fork added there is not exempt.
    """
    rel = "autobot_shared/text_tokens.py"
    source = (repo_root() / rel).read_text(encoding="utf-8")
    assert "def word_token_list(" in source and "def _pattern(" in source
    assert 'separator = f"' in source, f"{rel} no longer composes its pattern -- recognise it by literal again"
    concept = next(c for c in CONCEPTS if c.name == "word-tokenizer")
    literals, _ = _regex_literals()
    held = [pat for r, _, pat in literals if r == rel and concept.recognizer.search(pat)]
    assert not held, f"{rel} holds literal tokenizer patterns {held}; list it as canonical instead"


@pytest.mark.parametrize("split_underscore", [True, False])
def test_the_word_tokenizer_recognizer_matches_the_real_canonical_pattern(split_underscore: bool) -> None:
    """The recognizer must match the pattern `word_token_list` really compiles, not a synthetic one.

    The canonical holds no literal, so `test_each_concept_recognises_its_own_canonical` is
    vacuous for it; without this a recognizer that stopped matching the real tokenizer passes.
    """
    from autobot_shared import text_tokens

    concept = next(c for c in CONCEPTS if c.name == "word-tokenizer")
    real = text_tokens._pattern(split_underscore).pattern
    assert concept.recognizer.search(real), f"recognizer no longer matches the real pattern {real[:80]!r}"


def test_the_blind_spots_are_recorded() -> None:
    """`git_refs.py` is deliberately absent, and this asserts why.

    Its pattern is an f-string over `REF_CHARS`, so it is an `ast.JoinedStr` and no
    literal sweep can see it. Adding a `git-revision` concept here would report "0
    found" about the guard's own blindness rather than about the tree. If that pattern
    ever becomes a plain literal, this test fails and the concept should be added.
    """
    source = (repo_root() / "autobot_shared/git_refs.py").read_text(encoding="utf-8")
    assert 'rf"' in source or 'f"' in source, "git_refs.py no longer composes its pattern — add the concept"
    literals, _ = _regex_literals()
    from_git_refs = [pat for rel, _, pat in literals if rel == "autobot_shared/git_refs.py"]
    assert not any("A-Za-z0-9" in pat for pat in from_git_refs), (
        "git_refs.py now holds a literal revision pattern — a `git-revision` concept "
        "can and should be added to CONCEPTS."
    )


# --------------------------------------------------------------------------
# The blind spot that actually cost something (#18093)
# --------------------------------------------------------------------------

#: Front-matter fence detection written WITHOUT a regex. `doc_indexer._parse_frontmatter`
#: was an eighth variant using `content.startswith("---")` plus `content.find("\n---", 3)`,
#: `scripts/compile_changelog.py` a ninth using `find("---", 3)`, and
#: `optimize_agents.py` a tenth using `split("---", 2)`. Every assertion above was blind
#: to all three, because none of them calls `re` for the fence.
#:
#: TWO signals are required, not one. `.startswith("---")` alone is ambiguous: in a diff
#: parser `line.startswith("-") and not line.startswith("---")` means "a removed line,
#: excluding the file header", which is a different concept entirely. Flagging on that
#: alone reported four false positives (`analytics_code_review`, `code_review_engine`,
#: `analytics_code_generation`, `security_tool_parsers`). So a file must ALSO mention
#: front matter by name.
_STRING_FENCE_CALLS = (
    '.startswith("---")',
    ".startswith('---')",
    '.find("---"',
    ".find('---'",
    '.split("---"',
    ".split('---'",
)

_STRING_FENCE_ALLOWED = {
    "autobot_shared/frontmatter.py": "the canonical parser; `startswith` is its fast reject",
}


def _mentions_frontmatter(source: str) -> bool:
    lowered = source.lower()
    return "frontmatter" in lowered or "front matter" in lowered or "front-matter" in lowered


def test_no_frontmatter_fence_is_detected_with_string_methods() -> None:
    """The shape that evaded the regex sweep, and cost three missed variants.

    Not hypothetical tidiness: an eighth front-matter variant lived in
    `services/knowledge/doc_indexer.py` for the whole time the other seven were being
    consolidated, because it never called `re` for the fence. Two more followed.
    """
    root = repo_root()
    offenders: list[str] = []
    for rel in _tracked_python_files():
        if _is_test(rel) or rel in _STRING_FENCE_ALLOWED:
            continue
        try:
            source = (root / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        if not _mentions_frontmatter(source):
            continue
        for needle in _STRING_FENCE_CALLS:
            if needle in source:
                offenders.append(f"{rel}: {needle}")
                break
    assert not offenders, (
        "#18093: front-matter fence detection written with string methods, which the "
        f"regex sweep above cannot see: {sorted(offenders)}. Use "
        "`autobot_shared.frontmatter.split_frontmatter`."
    )


def test_the_discriminator_needs_both_signals() -> None:
    """Pinned against synthetic source, because the one-signal version was wrong.

    A diff parser contains `.startswith("---")` and is not a front-matter parser. If
    this guard ever goes back to a single signal it will report those again.
    """
    diff_parser = 'if line.startswith("-") and not line.startswith("---"):\n    pass\n'
    assert not _mentions_frontmatter(diff_parser)
    real = 'def parse(c):\n    """Extract frontmatter."""\n    return c.split("---", 2)\n'
    assert _mentions_frontmatter(real)
    assert any(n in real for n in _STRING_FENCE_CALLS)


@pytest.mark.parametrize("rel", sorted(_STRING_FENCE_ALLOWED))
def test_the_string_fence_allowlist_still_holds_what_it_claims(rel: str) -> None:
    source = (repo_root() / rel).read_text(encoding="utf-8")
    assert any(n in source for n in _STRING_FENCE_CALLS), (
        f"#18093: {rel} is allowlisted for string-method fence detection but no longer " "does any. Remove the entry."
    )
