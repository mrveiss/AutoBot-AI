# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The frontend API contract's UNRESOLVED_COUNT can only shrink against the merge base (#22613 AC5).

The shared contract check (``libs/autobot-ui/src/testing/apiContract.ts``) compares the number of call sites
whose path it cannot resolve with ``UNRESOLVED_COUNT``, a constant each app's spec commits. That comparison is an
exact match, so a count that falls must be re-committed; it cannot see a PR that RAISES the constant to make a new
unresolvable call pass. This guard closes that: each app's constant may not exceed what it was at the base.

Mechanism: the repo's merge-base ratchet (``repo_tests/_ratchet_base.py``, #19283, #19673), not a second recorded
number. The base is read through ``base_text``/``raised_known_entries``, so CI (``AUTOBOT_RATCHET_BASE_SHA`` or
``HEAD^1``, ``fetch-depth: 2``) and a local clone (``git merge-base HEAD origin/main``) resolve it exactly as the
other ratchets do, and an unreadable base raises ``BaseUnavailable`` instead of reading as "nothing rose". A spec
file the base did not have starts at its first measurement (``raised_known_entries``'s convention, #20004).

Not line-keyed: the constant is found by name, so a merge of main that moves it needs no edit here. The row set
(which sites are unresolved) is not compared: the contract check keeps no per-row baseline for UNRESOLVED sites,
only the count.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import BaseUnavailable, base_commit, base_text, raised_known_entries

from autobot_shared.isolated_git import git, make_repo

_COUNT_FILES = (
    "autobot-frontend/src/__tests__/apiContract.test.ts",
    "autobot-slm-frontend/src/utils/apiContract.test.ts",
)
_COUNT_RE = re.compile(r"^(?:export\s+)?const UNRESOLVED_COUNT\s*=\s*(\d+)\b", re.MULTILINE)


def _count_in(text: str, rel: str) -> int | None:
    """The one ``UNRESOLVED_COUNT`` constant in *text*, None if there is none; two is ambiguous and raises."""
    found = _COUNT_RE.findall(text)
    if len(found) > 1:
        raise AssertionError(f"{rel} declares UNRESOLVED_COUNT {len(found)} times; the guard cannot pick one")
    return int(found[0]) if found else None


def head_counts(root: Path) -> dict[str, int]:
    """Each app spec's committed count in the working tree; a spec that cannot be read or names none is a finding."""
    counts: dict[str, int] = {}
    for rel in _COUNT_FILES:
        count = _count_in((root / rel).read_text(encoding="utf-8"), rel)
        assert count is not None, f"{rel} no longer declares `const UNRESOLVED_COUNT = N`; this guard reads it by name"
        counts[rel] = count
    return counts


def base_counts(root: Path, sha: str) -> dict[str, int]:
    """Each spec's count at *sha*; a spec or constant the base lacks is left out (it starts at its first measure)."""
    texts = {rel: base_text(root, rel, sha) for rel in _COUNT_FILES}
    counts = {rel: _count_in(text, rel) for rel, text in texts.items() if text is not None}
    return {rel: n for rel, n in counts.items() if n is not None}


def raised_unresolved(root: Path, sha: str | None = None) -> dict[str, tuple[int, int]]:
    """``{spec: (base count, now)}`` for every spec whose UNRESOLVED_COUNT rose against the base."""
    sha = sha or base_commit(root)
    return raised_known_entries(head_counts(root), base_counts(root, sha))


def test_the_unresolved_count_was_not_raised_against_the_base() -> None:
    now = head_counts(repo_root())
    # Reach, not findings: both specs were read and declare the constant (head_counts asserts each); 0 is a valid count.
    assert set(now) == set(_COUNT_FILES), now
    raised = raised_unresolved(repo_root())
    assert not raised, (
        f"UNRESOLVED_COUNT rose against the base (base, now): {raised}. Wire the new call to a served route or "
        "remove it; the count only shrinks (#22613)."
    )


def _spec(root: Path, rel: str, count: int | None) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    body = "" if count is None else f"// the rows\nconst UNRESOLVED_COUNT = {count}\n"
    (root / rel).write_text(f"import x from 'y'\n{body}", encoding="utf-8")


def _commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c")
    return git(root, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    """A repo whose base commit holds both specs, main at 185 and SLM at 35."""
    root = make_repo(tmp_path)
    _spec(root, _COUNT_FILES[0], 185)
    _spec(root, _COUNT_FILES[1], 35)
    return root, _commit(root)


@pytest.mark.parametrize("which, base_n", [(0, 185), (1, 35)])
def test_an_increase_fails_for_either_app(repo, which: int, base_n: int) -> None:
    root, base = repo
    _spec(root, _COUNT_FILES[which], base_n + 1)
    assert raised_unresolved(root, base) == {_COUNT_FILES[which]: (base_n, base_n + 1)}


def test_an_equal_count_passes(repo) -> None:
    root, base = repo
    assert raised_unresolved(root, base) == {}


def test_a_decrease_passes_and_a_later_raise_is_measured_from_the_lower_base(repo) -> None:
    root, base = repo
    _spec(root, _COUNT_FILES[0], 180)
    assert raised_unresolved(root, base) == {}
    lowered = _commit(root)
    _spec(root, _COUNT_FILES[0], 181)  # the old ceiling was 185: the cut cannot be spent back
    assert raised_unresolved(root, lowered) == {_COUNT_FILES[0]: (180, 181)}


def test_a_decrease_in_one_app_does_not_license_a_raise_in_the_other(repo) -> None:
    root, base = repo
    _spec(root, _COUNT_FILES[0], 100)
    _spec(root, _COUNT_FILES[1], 36)
    assert raised_unresolved(root, base) == {_COUNT_FILES[1]: (35, 36)}


def test_a_spec_the_base_lacks_starts_at_its_first_measurement(repo) -> None:
    root, base = repo
    git(root, "rm", "-q", "-f", _COUNT_FILES[1])
    base = _commit(root)
    _spec(root, _COUNT_FILES[1], 900)
    assert raised_unresolved(root, base) == {}


def test_a_head_spec_that_lost_its_constant_is_a_finding_not_a_pass(repo) -> None:
    root, base = repo
    _spec(root, _COUNT_FILES[0], None)
    with pytest.raises(AssertionError, match="no longer declares"):
        raised_unresolved(root, base)


def test_a_duplicate_declaration_is_ambiguous_not_the_first_match() -> None:
    with pytest.raises(AssertionError, match="2 times"):
        _count_in("const UNRESOLVED_COUNT = 1\nconst UNRESOLVED_COUNT = 9\n", "x.ts")
    assert _count_in("// const UNRESOLVED_COUNT = 9\nconst UNRESOLVED_COUNT = 1\n", "x.ts") == 1


def test_an_unreadable_base_refuses_instead_of_reading_as_nothing_rose(repo) -> None:
    root, _ = repo
    with pytest.raises(BaseUnavailable):
        raised_unresolved(root, "0" * 40)
