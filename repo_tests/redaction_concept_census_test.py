# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""An eighth module must not start deciding what a secret looks like (#16688).

WHAT THIS PINS, AND WHY IT IS NOT A CLONE COUNT
-----------------------------------------------
``jscpd -k 70 -l 8`` over the redaction modules finds **zero** clone lines: they
are *forks*, not copies, and a fork shares no 8-line run with its sibling. The
duplication guard is therefore structurally blind to this whole class of
problem (#17312) — ``MAX_DUP_LINES`` does not move when another redactor lands,
and it does not move when one is removed either.

So this guard counts *implementations of a concept*, not duplicated text. The
concept is *"deciding what a secret or a piece of PII looks like"*, and the
census is the set of modules that own a **detector** for it — a compiled
pattern or a vocabulary of credential nouns that the module itself declares.

CALLING A REDACTOR IS NOT IMPLEMENTING ONE
-------------------------------------------
``autobot-backend/security/chat_message_safety.py`` is 114 lines of redaction
policy on the chat path and is deliberately **not** in the census: it declares
no pattern and no vocabulary, it composes ``pii_pipeline.scrub_outbound`` and
``prompt_injection_detector``. That is the end state this guard exists to
protect — a new caller should look like that one. Counting it would punish the
shape we want.

``llm_shared/credential_redaction.py`` IS in the census, because it still
declares ``API_KEY_PATTERNS`` of its own on top of the shared vocabulary it now
derives ``SENSITIVE_KEYS`` from (#16688). If those patterns are folded into
``secret_redaction`` later, drop it from ``_CENSUS`` and the count falls to 2.

WHAT TO DO WHEN THIS TEST FAILS
--------------------------------
It means a module started declaring its own idea of a secret. Almost always the
fix is to call an existing redactor instead — ``docs/developer/REDACTION_BOUNDARY.md``
says which one owns which shape. Add to ``_CENSUS`` only if the new module owns
a genuinely new *shape* of the problem, and say so in that document in the same
PR. Raising the count to make a red test green is the failure this guard is
written against.

ONE CANONICAL CREDENTIAL MATCHER (#17336, #17337)
--------------------------------------------------
``autobot_shared/secret_redaction.py`` is the only module that decides whether a
*name* is a credential: one shared vocabulary, two named policies
(``MatchPolicy.PRECISE`` / ``BROAD``). ``security/redaction.py``, ``cot_events``,
``portability`` and ``config_revision_service`` left the census by deriving from
it. Two further guards below pin that: no other module may define the matcher's
entry points, and no module outside a shrink-only baseline may declare its own
key-name vocabulary. Each has a contrast pair that proves it fires.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, List, Set

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

REPO_ROOT = repo_root()

# The census. Seven at #16688, three after #17336 (the two "canonical" redactors
# became one) and #17337 (the three private key-name vocabularies derived from it).
# The count may fall, never grow.
_CENSUS: Set[str] = {
    "autobot_shared/secret_redaction.py",  # THE canonical module: CREDENTIAL_SUFFIXES + 2 MatchPolicy
    "autobot-backend/a2a/pii_pipeline.py",  # PIIType x14 + policy table, regex detectors
    "autobot-backend/llm_shared/credential_redaction.py",  # API_KEY_PATTERNS (SENSITIVE_KEYS derived)
}

#: The canonical matcher and its vocabulary sibling (#18194, split for the 600-line ceiling; the
#: pair is ONE module -- `secret_redaction` re-exports every name). A THIRD file is a fork.
CANONICAL_MATCHER = "autobot_shared/secret_redaction.py"
CANONICAL_HOMES = [CANONICAL_MATCHER, "autobot_shared/secret_redaction_vocabulary.py"]

#: Top-level names that ARE the credential-name matcher / log-line redactors. A
#: second definition anywhere is a second implementation, whatever it is called.
_MATCHER_ENTRY_POINTS = frozenset(
    {"is_credential_field", "redact_mapping", "redact_text", "redact_value", "redact_content", "MatchPolicy"}
    | {"redact_nested", "matches_vocabulary", "is_quantity_field"}  # #18193 / #18205; #18194 helpers
)

# Verbs that make a module a redactor rather than a module that merely mentions
# one. Matched against top-level def/class names only.
_REDACTION_VERBS = ("redact", "scrub", "sanitiz", "mask")

# Nouns that make a compiled pattern or a literal collection a *secret detector*
# rather than an unrelated regex. Matched inside string literals.
_SECRET_NOUNS = (
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
    "api_key",
    "api-key",
    "apikey",
    "authorization",
    "bearer",
    "private key",
    "private_key",
    "access_key",
    "ssn",
    "credit_card",
    "aws_access",
    "jwt",
    "-----begin",
    "eyj",
)

_SKIP_PREFIXES = (".worktrees/", "docs/", "repo_tests/")


def _tracked_sources(root: Path = REPO_ROOT) -> List[str]:
    """Repo-relative paths of every tracked, non-test production Python file.

    Enumerated through the ONE canonical helper, not a private ``git ls-files``
    (#15926). ``one_git_enumeration_15926_test`` counts direct invocations across
    ``repo_tests/`` and its floor only ever shrinks, so a new guard that shells
    out for itself is a regression even when it works -- and a census guard
    forking the repo's enumeration, in a PR about forks, would be a poor joke.
    The directory exclusions become git ``:(exclude)`` pathspecs so git does the
    matching, rather than a second matcher in Python that can disagree with the
    first (#15510).
    """
    # `reach_declarations_test` drives every declaration against an EMPTY
    # repository and demands ReachFloorError specifically, which is the only
    # exception the floor itself raises. `tracked_paths` refuses an empty
    # enumeration with EmptyEnumeration -- right for a guard that would
    # otherwise pass on nothing, wrong here, because letting it escape means the
    # declaration fails loudly while saying nothing about whether its floor
    # binds. Returning empty puts the refusal back where the floor can make it.
    try:
        found = tracked_paths(root, "*.py", exclude=tuple(p.rstrip("/") for p in _SKIP_PREFIXES))
    except EmptyEnumeration:
        return []
    kept: List[str] = []
    for name in found:
        # Relative, never absolute: an absolute prefix does not match inside a
        # worktree, which is where this suite actually runs.
        if not name or name.startswith(_SKIP_PREFIXES):
            continue
        base = name.rsplit("/", 1)[-1]
        # A directory called tests/ may hold non-test helpers, so exclude by
        # file name rather than by directory (#15258).
        if base.startswith("test_") or base.endswith("_test.py") or base == "conftest.py":
            continue
        kept.append(name)
    return kept


def _mentions_secret(text: str) -> bool:
    lowered = text.lower()
    return any(noun in lowered for noun in _SECRET_NOUNS)


def _compiles_secret_pattern(node: ast.AST) -> bool:
    """A ``re.compile(...)`` whose pattern text names a secret.

    The pattern may be built from an f-string or concatenation, so every string
    constant reachable from the call's arguments is considered — not just a
    single literal first argument.
    """
    for call in ast.walk(node):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "compile"):
            continue
        for arg in call.args:
            for const in ast.walk(arg):
                if isinstance(const, ast.Constant) and isinstance(const.value, str) and _mentions_secret(const.value):
                    return True
    return False


def _declares_secret_vocabulary(node: ast.AST) -> bool:
    """A collection literal of >=3 strings that are themselves secret nouns.

    The >=3 floor is what separates a vocabulary from an ordinary string. A
    scalar placeholder (``_REDACTED = "<redacted>"``), an event name
    (``CREDENTIAL_REDACTED = "credential_redacted"``) and a Redis key prefix
    (``"chat:tokens:"``) all mention a secret noun without deciding anything,
    and each produced a false positive before this floor existed.
    """
    for coll in ast.walk(node):
        if not isinstance(coll, (ast.Tuple, ast.List, ast.Set)):
            continue
        strings = [e.value for e in coll.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if len(strings) >= 3 and sum(1 for s in strings if _mentions_secret(s)) >= 3:
            return True
    return False


def _declares_secret_enum(tree: ast.Module) -> bool:
    """A class whose members are >=3 secret/PII type names.

    ``a2a/pii_pipeline.py`` keeps its vocabulary in ``PIIType`` and builds its
    regexes inside ``_build_detectors()``, so a module-level-assignment-only
    rule misses the single largest implementation in the tree.
    """
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        values = [
            stmt.value.value
            for stmt in node.body
            if isinstance(stmt, ast.Assign)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ]
        if sum(1 for v in values if _mentions_secret(v)) >= 3:
            return True
    return False


def _declares_own_detector(tree: ast.Module) -> bool:
    """True when the module declares a secret detector of its own.

    A detector is a compiled pattern naming a secret, a vocabulary of secret
    nouns, or an enum of secret/PII types — declared at module level or inside
    a module-level function (the detector-builder shape). Importing someone
    else's detector is not declaring one, which is the whole distinction this
    guard turns on.
    """
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            if node.value is not None and (
                _compiles_secret_pattern(node.value) or _declares_secret_vocabulary(node.value)
            ):
                return True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _compiles_secret_pattern(node) or _declares_secret_vocabulary(node):
                return True
    return _declares_secret_enum(tree)


def _defines_redaction_api(tree: ast.Module) -> bool:
    """True when the module exposes a top-level redact/scrub/mask entry point."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            lowered = node.name.lower()
            if any(verb in lowered for verb in _REDACTION_VERBS):
                return True
    return False


def is_redaction_implementation(source: str) -> bool:
    """Both decides *and* detects — the property the census counts.

    Pure function of the source text so the planted-fork test below can prove
    the rule fires on a module that shares no text with any real one.

    Raises ``SyntaxError`` rather than returning False on unparseable input.
    Swallowing it here would let a file the census *could not read* be reported
    as a file with *nothing to find* — the exact conflation
    MEASUREMENT_DISCIPLINE forbids. The sweep below catches it per file and
    fails with the path.
    """
    tree = parse_cache.parse(source)
    return _defines_redaction_api(tree) and _declares_own_detector(tree)


#: A sweep that reads nothing reports clean over anything. This started life as
#: a hand-rolled `_MIN_SOURCE_FILES` constant and is migrated to `declare()`
#: under #15928's rule: a reach-sized floor chosen by feel decays silently. It
#: had -- the felt number sat far below the tree it claimed to bind, and would
#: have passed over a sweep that lost more than half the codebase. The figures
#: are on #15928, measured.
#:
#: The population was re-measured from scratch with a throwaway script rather
#: than carried across, which is what #15928 requires. growth=300 matches the
#: sibling declaration in prompt_injection_detector_strict_mode_test over a
#: population of similar size.
REACH = declare(
    "redaction-concept-census",
    discover=_tracked_sources,
    # The floor is computed from the base commit (#19676); growth=300 buys room for ordinary
    # growth instead of a handful of files.
    #
    # NO MEASURED NUMBERS HERE, deliberately: prose citing a measurement survives the rebase
    # that changes it -- the resolver owns the value and nothing owns the sentence.
    growth=300,
    what="tracked production python files",
)

_SOURCES = _tracked_sources()


def test_every_censused_module_still_exists() -> None:
    """A census entry that has been moved or deleted must fail loudly, not silently shrink."""
    missing = sorted(p for p in _CENSUS if not (REPO_ROOT / p).is_file())
    assert not missing, (
        f"census names {len(missing)} module(s) that no longer exist: {missing}. "
        "If one was consolidated away, remove it from _CENSUS and say so in "
        "docs/developer/REDACTION_BOUNDARY.md — do not leave the census stale."
    )


def test_no_new_redaction_implementation() -> None:
    """The count of modules deciding what a secret looks like may fall, never grow."""
    found: Set[str] = set()
    unreadable: List[str] = []
    parsed = 0
    for rel in _SOURCES:
        path = REPO_ROOT / rel
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:  # pragma: no cover - defensive
            unreadable.append(f"{rel}: {exc}")
            continue
        try:
            if is_redaction_implementation(source):
                found.add(rel)
            parsed += 1
        except SyntaxError as exc:  # pragma: no cover - defensive
            unreadable.append(f"{rel}: unparseable ({exc})")

    # Candidates are not coverage: the declaration's floor bounds what was
    # LISTED, this bounds what was actually parsed. Without it the census could
    # enumerate the whole tree, fail to parse most of it, and report the same
    # clean as a tree with nothing to find.
    REACH.completed(parsed)

    # A file the census could not read is NOT a file with nothing in it. Failing
    # here is the difference between "no new implementations" and "did not look"
    # (#17312 acceptance criterion 2).
    assert not unreadable, (
        f"census could not examine {len(unreadable)} file(s), so it cannot report " f"clean: {unreadable[:5]}"
    )

    new = sorted(found - _CENSUS)
    assert not new, (
        f"{len(new)} module(s) outside the census now declare their own secret "
        f"detector AND expose a redact/scrub entry point: {new}\n\n"
        "Call an existing redactor instead — docs/developer/REDACTION_BOUNDARY.md "
        "says which one owns which shape of the problem. "
        "autobot-backend/security/chat_message_safety.py is the worked example: "
        "it is redaction policy that declares no detector of its own, so it is "
        "not in the census.\n"
        "Adding the module to _CENSUS is correct ONLY if it owns a genuinely new "
        "shape, and that belongs in REDACTION_BOUNDARY.md in the same PR."
    )


def test_census_is_not_silently_over_counting() -> None:
    """Every censused module must still satisfy the rule that put it there.

    Without this, a module could be consolidated onto another and stay in
    ``_CENSUS`` forever, holding the count up and hiding the win.
    """
    no_longer: List[str] = []
    for rel in sorted(_CENSUS):
        # Deliberately unguarded: a censused module that will not parse is a
        # broken tree, and must fail loudly here rather than be scored.
        source = (REPO_ROOT / rel).read_text(encoding="utf-8")
        if not is_redaction_implementation(source):
            no_longer.append(rel)
    assert not no_longer, (
        f"{no_longer} no longer declare their own detector — the consolidation "
        "landed. Remove them from _CENSUS and update REDACTION_BOUNDARY.md."
    )


# ---------------------------------------------------------------------------
# The rule must fire on a DRIFTED fork, not only on an identical copy (#17312).
# ---------------------------------------------------------------------------

# Shares no 8-line run and no 70-token sequence with any module in the census —
# different names, different nouns, different structure. jscpd reports nothing
# for it; this guard must still catch it.
_PLANTED_DRIFTED_FORK = """
import re

_MY_OWN_PATTERNS = [
    re.compile(r"password\\s*=\\s*(\\S+)"),
    re.compile(r"x-authorization:\\s*(\\S+)"),
]


def sanitize_payload(blob: str) -> str:
    for rx in _MY_OWN_PATTERNS:
        blob = rx.sub("<gone>", blob)
    return blob
"""

# Redaction policy that declares nothing of its own — the shape we want.
_PLANTED_PURE_COMPOSITION = """
from a2a.pii_pipeline import scrub_outbound


def scrub_everything(text: str) -> str:
    return scrub_outbound(text).text
"""

# A detector vocabulary with no redaction entry point — e.g. an audit rule list.
_PLANTED_DETECTOR_ONLY = """
INTERESTING = ("password", "token")


def count_hits(text: str) -> int:
    return sum(text.count(word) for word in INTERESTING)
"""


@pytest.mark.parametrize(
    "label,source,expected",
    [
        ("drifted fork sharing no text with any censused module", _PLANTED_DRIFTED_FORK, True),
        ("pure composition, declares no detector", _PLANTED_PURE_COMPOSITION, False),
        ("detector vocabulary with no redaction API", _PLANTED_DETECTOR_ONLY, False),
    ],
)
def test_rule_fires_on_drift_not_on_similarity(label: str, source: str, expected: bool) -> None:
    assert is_redaction_implementation(source) is expected, label


def test_an_unparseable_file_is_a_failure_not_a_clean_report() -> None:
    """A census that cannot read a file must say so, never score it as empty."""
    with pytest.raises(SyntaxError):
        is_redaction_implementation("def broken(:\n")


# ---------------------------------------------------------------------------
# One matcher, no private key-name vocabularies (#17336, #17337).
# ---------------------------------------------------------------------------


def _top_level_names(source: str) -> Set[str]:
    return {
        node.name
        for node in parse_cache.parse(source).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def defines_matcher_entry_point(source: str) -> bool:
    """True when the module defines a top-level name of the canonical matcher."""
    return bool(_top_level_names(source) & _MATCHER_ENTRY_POINTS)


def _vocabulary_nouns() -> Set[str]:
    from autobot_shared.secret_redaction import BROAD_FRAGMENTS

    return set(BROAD_FRAGMENTS) | {"apikey", "passwd", "pwd"}


def _is_nounish(text: str, nouns: Set[str]) -> bool:
    lowered = text.lower().replace("-", "_")
    if not re.fullmatch(r"[a-z_]+", lowered):
        return False
    parts = lowered.split("_")
    return lowered in nouns or parts[-1] in nouns or parts[0] in nouns


def _dunder_all_collections(tree: ast.AST) -> Set[int]:
    """Ids of the ``__all__`` list literals: export names, never key names (#18169)."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
    }


def declares_key_name_vocabulary(source: str) -> bool:
    """A collection literal (anywhere) that is mostly credential key names.

    >=3 strings and >=60% of them equal a shared-vocabulary noun or start/end
    with one after ``_`` splitting. Wider than ``_declares_secret_vocabulary``:
    it needs no redact/scrub entry point, because ``cot_events`` and
    ``config_revision_service`` carried private vocabularies behind
    ``_is_sensitive`` / ``_is_secret_key``, which the census rule cannot see.
    """
    nouns = _vocabulary_nouns()
    tree = parse_cache.parse(source)
    exports = _dunder_all_collections(tree)
    for coll in ast.walk(tree):
        if not isinstance(coll, (ast.Tuple, ast.List, ast.Set)) or id(coll) in exports:
            continue
        strings = [e.value for e in coll.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if len(strings) >= 3 and sum(_is_nounish(x, nouns) for x in strings) >= max(3, 0.6 * len(strings)):
            return True
    return False


#: Modules OUTSIDE the canonical one that still declare a key-name-shaped list, each with its verdict (#18169).
#: The first measurement (#17336/#17337) found 18; #18169 read every one. ``template.py`` derives from the
#: canonical matcher now and left. Two more are redaction forks DEFERRED because an open PR holds the file;
#: ``run_credential_loader.py`` was an ``__all__`` list (rule above); the other 14 are a different concept (not "mask a secret before it is logged, stored or shown"). Entries
#: may only be REMOVED: a new private vocabulary fails the test below instead of joining this table.
_VOCABULARY_BASELINE: Dict[str, str] = {
    # -- redaction forks, deferred: an open PR holds the file ---------------------------------------
    "autobot-backend/config/async_ops.py": "DEFERRED fork (mask before Redis cache): open PR 22423 holds the file",
    "autobot-backend/services/audit_logger.py": "DEFERRED fork (drop keys from audit details): open PR 22385",
    # -- a different concept ------------------------------------------------------------------------
    "autobot-backend/api/http_client_mcp.py": "request headers the MCP client refuses to SEND (exact deny-list)",
    "autobot-backend/api/log_forwarding.py": "UI schema of the optional fields per destination type",
    "autobot-backend/autobot_memory_graph/secrets.py": "enum of valid secret_type values for a graph entity",
    "autobot-backend/code_analysis/src/api_consistency_analyzer.py": "auth keywords read off route decorators",
    "autobot-backend/code_analysis/src/env_analyzer.py": "classifies hardcoded values found in analysed code",
    "autobot-backend/judges/security_risk_judge.py": "risk keywords in a file path the agent wants to touch",
    "autobot-backend/knowledge/search_quality.py": "query-expansion synonyms and topic keywords",
    "autobot-backend/llc/adapters/claude_code_subscription_adapter.py": "env vars STRIPPED to force subscription mode",
    "autobot-backend/llc/api/costs.py": "provider usage field names (token COUNTS, not credentials)",
    "autobot-backend/middleware/idempotency_middleware.py": "headers hashed to namespace an idempotency key",
    "autobot-backend/security/enterprise/threat_detection/types.py": "resource keywords that raise a threat score",
    "autobot-backend/services/provider_key_vault.py": "env var names of provider keys to read from the vault",
    "autobot_shared/field_encryption.py": "closed set of SSO fields encrypted at rest (decrypt must be symmetric)",
    "autobot_shared/security/ssrf_guard.py": "exact headers dropped on a cross-origin redirect (a pattern would over-strip)",
}


def test_credential_matcher_has_exactly_one_home() -> None:
    """No module but the canonical one may define the matcher's entry points."""
    homes: List[str] = []
    for rel in _SOURCES:
        source = (REPO_ROOT / rel).read_text(encoding="utf-8")
        if defines_matcher_entry_point(source):
            homes.append(rel)
    REACH.completed(len(_SOURCES))
    assert homes == CANONICAL_HOMES, (
        f"credential-name matcher defined in {homes}, expected only {CANONICAL_HOMES}. "
        "A second implementation is the fork #17336 merged away: add a MatchPolicy "
        "or a vocabulary noun to secret_redaction.py instead."
    )


def test_no_new_private_key_name_vocabulary() -> None:
    """A vocabulary of credential key names outside the baseline fails (#17337)."""
    found = {
        rel
        for rel in _SOURCES
        if rel not in CANONICAL_HOMES and declares_key_name_vocabulary((REPO_ROOT / rel).read_text(encoding="utf-8"))
    }
    new = sorted(found - _VOCABULARY_BASELINE.keys())
    assert not new, (
        f"{new} declare their own credential key-name vocabulary. Derive from "
        "autobot_shared.secret_redaction (is_credential_field + MatchPolicy) "
        "instead of listing nouns; see docs/developer/REDACTION_BOUNDARY.md."
    )


def test_vocabulary_baseline_is_not_stale() -> None:
    """A baseline entry that no longer declares a vocabulary must be removed."""
    stale = sorted(
        rel
        for rel in _VOCABULARY_BASELINE
        if not declares_key_name_vocabulary((REPO_ROOT / rel).read_text(encoding="utf-8"))
    )
    assert not stale, f"vocabulary baseline names modules that no longer declare one: {stale}; shrink it."


_PLANTED_PRIVATE_VOCABULARY = """
_HIDE = frozenset(["password", "secret", "key", "token"])


def _is_secret_key(name):
    return any(h in name.lower() for h in _HIDE)
"""

_PLANTED_SECOND_MATCHER = """
def is_credential_field(name):
    return name.endswith("_key")
"""

_PLANTED_DERIVES_FROM_CANONICAL = """
from autobot_shared.secret_redaction import MatchPolicy, is_credential_field


def _is_secret_key(name):
    return is_credential_field(name, MatchPolicy.BROAD)
"""

_PLANTED_UNRELATED_LIST = """
_PHASES = ("plan", "build", "review", "ship")
"""

_PLANTED_EXPORT_LIST = """
__all__ = ["load_user_provider_credentials", "inject_user_credentials", "inject_runtime_credentials"]
"""

_PLANTED_EXPORT_LIST_PLUS_REAL_ONE = _PLANTED_EXPORT_LIST + _PLANTED_PRIVATE_VOCABULARY


@pytest.mark.parametrize(
    "label,source,expected",
    [
        ("private key-name vocabulary behind an innocuous predicate", _PLANTED_PRIVATE_VOCABULARY, True),
        ("derives from the canonical matcher", _PLANTED_DERIVES_FROM_CANONICAL, False),
        ("unrelated string list", _PLANTED_UNRELATED_LIST, False),
        ("an __all__ export list is not key names (#18169)", _PLANTED_EXPORT_LIST, False),
        ("an __all__ list does not hide a real vocabulary beside it", _PLANTED_EXPORT_LIST_PLUS_REAL_ONE, True),
    ],
)
def test_vocabulary_rule_fires_on_a_private_list_not_on_a_caller(label: str, source: str, expected: bool) -> None:
    assert declares_key_name_vocabulary(source) is expected, label


@pytest.mark.parametrize(
    "label,source,expected",
    [
        ("a second is_credential_field", _PLANTED_SECOND_MATCHER, True),
        ("a caller of the canonical matcher", _PLANTED_DERIVES_FROM_CANONICAL, False),
    ],
)
def test_matcher_rule_fires_on_a_second_definition_not_on_a_caller(label: str, source: str, expected: bool) -> None:
    assert defines_matcher_entry_point(source) is expected, label


def test_every_baseline_entry_states_its_verdict() -> None:
    """A baseline entry without a reason is an exemption nobody read (#18169)."""
    assert all(len(reason.split()) >= 4 for reason in _VOCABULARY_BASELINE.values())
