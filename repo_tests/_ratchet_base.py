# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The base a change is ratcheted against, read fail-closed (#19283).

Down-only ratchets used hand-maintained totals (MAX_CEILING_TOTAL, TOTAL_OCCURRENCES,
css_rule_declarations) or a second mirrored table, so that raising an entry would show up
somewhere. Every PR that lowered a different entry also edited that one total line, and two
such PRs always conflicted. The tripwire here is the base commit instead: each entry must not
exceed what the same table said at the base, and an entry the base did not have is a raise.
Nothing is hand-summed, so PRs that lower different entries touch different lines.

The base is:
- in CI (``GITHUB_ACTIONS``): ``AUTOBOT_RATCHET_BASE_SHA`` when ci.yml sets it -- a merge
  group's ``base_sha``, on a push to main the commit main pointed at before, or on a pull
  request into ``release`` the head's merge base with main (#19466: gates judge only commits
  not already on main, so a promotion is not re-judged against the weeks-old release tip), or on a
  dispatched pull request run (#20825) its validated merge base (``inputs.base_sha``) -- else ``HEAD^1``.
  A ``workflow_dispatch`` run with no base REFUSES: it tests a branch head, whose ``HEAD^1`` is the
  previous commit of the branch and not its base. The one exception is a nightly of main (#23643,
  ``AUTOBOT_NIGHTLY`` on ``refs/heads/main``): it tests main's tip, so ``HEAD^1`` is main before its last
  merge, the same base a scheduled nightly reads. Workflow code never spells ``HEAD^1`` itself (#20825,
  ``pr_event_fields_are_gone_test``), so this is the rule's one home. The checkout needs ``fetch-depth: 2``.
- elsewhere: ``git merge-base HEAD <AUTOBOT_RATCHET_BASE_REF, default origin/main>``.

A PR run that spans a raise can be cancelled, so the backstop is main's own push run: its base
is ``github.event.before``, always an ancestor, so a raise that slipped through turns main red on
the push that lands it (#19283 review). A pull_request's ``before`` is the previous PR head --
orphaned by a rebase -- which is why ci.yml passes it only for pushes.

A table that moved path is read from its first path present at each base, so a rename PR lists
the old path after the new one (``base_table(root, ("new.py", "old.py"), NAME)``).

The size ratchets use it as a TIGHT gate, not only a tripwire (#19673): ``growth_over_base`` requires
``lines(F@HEAD) <= max(MAX_LINES, min(KNOWN_LARGE[F], lines(F@base)))``, with the base being the real merge base
above. A shrinking PR therefore never edits the shared ceiling table; a ceiling above the measured
size is harmless, and each checker's ``--repin-ceilings`` is an optional manual tidy.

If the base cannot be read, :class:`BaseUnavailable` is raised. It is never treated as
"nothing rose": a ratchet that cannot see its base has proved nothing.
"""

from __future__ import annotations

import ast
import io
import os
import subprocess
from pathlib import Path
from typing import Any

from autobot_shared.paths import scrubbed_git_env

BASE_REF_ENV = "AUTOBOT_RATCHET_BASE_REF"
BASE_SHA_ENV = "AUTOBOT_RATCHET_BASE_SHA"
NIGHTLY_ENV = "AUTOBOT_NIGHTLY"  # ci.yml: `inputs.nightly == true` (#23643)


class BaseUnavailable(RuntimeError):
    """The base commit (or a file at it) could not be read; the ratchet refuses to judge."""


class BaseHasNoTable(BaseUnavailable):
    """The base file was read, but holds no ``NAME = ...`` table: the table is new at this head (#21573).

    Only this case reads as an empty table (``base_table(..., absent_as_empty=True)``); an unreadable
    base is the parent error and is never an empty table.
    """


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60, env=scrubbed_git_env()
    )


def _nightly_of_main() -> bool:
    """A nightly (#23643) tests main's tip, so its ``HEAD^1`` is main before the last merge, whatever started it."""
    return os.environ.get(NIGHTLY_ENV) == "true" and os.environ.get("GITHUB_REF") == "refs/heads/main"


def base_commit(root: Path) -> str:
    """The commit this tree is ratcheted against (see the module docstring)."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        given = os.environ.get(BASE_SHA_ENV, "").strip()
        if given.strip("0"):  # a new branch's push carries before=000...0, which names no commit
            return _commit(root, given, BASE_SHA_ENV)
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and not _nightly_of_main():
            # A dispatched run tests a branch head (#20825): HEAD^1 there is the previous commit of the branch, not
            # its base. A complete, plausible, wrong answer, so refuse instead of reading it.
            raise BaseUnavailable(
                f"a workflow_dispatch run has no merge ref, so HEAD^1 is not the base. {BASE_SHA_ENV} must name the "
                "pull request's merge base (ci.yml passes inputs.base_sha); "
                "refusing rather than reporting 'nothing rose'."
            )
        out = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^1")
        if out.returncode != 0:
            raise BaseUnavailable(
                "HEAD^1 is missing, so the ratchet base cannot be read. The CI checkout needs "
                "`fetch-depth: 2` (#19283); refusing rather than reporting 'nothing rose'."
            )
        return out.stdout.strip()
    ref = os.environ.get(BASE_REF_ENV, "origin/main")
    out = _git(root, "merge-base", "HEAD", ref)
    if out.returncode != 0:
        raise BaseUnavailable(
            f"`git merge-base HEAD {ref}` failed ({out.stderr.strip()}); fetch {ref} or set {BASE_REF_ENV}."
        )
    return out.stdout.strip()


def _commit(root: Path, sha: str, source: str) -> str:
    """*sha* resolved to a commit in this clone, or BaseUnavailable naming where it came from."""
    out = _git(root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    if out.returncode != 0:
        raise BaseUnavailable(f"{source}={sha} is not a commit in this clone; ci.yml must fetch it first.")
    return out.stdout.strip()


def base_text(root: Path, rel: str, sha: str | None = None) -> str | None:
    """*rel*'s content at the base (or at *sha*), or None if the file did not exist there."""
    sha = sha or base_commit(root)
    out = _git(root, "show", f"{sha}:{rel}")
    if out.returncode == 0:
        return out.stdout
    # git's two phrasings for "this path is not in that commit"; anything else is a read failure. Some git
    # versions use the same phrasing for a sha that names no commit at all (2.34: "path 'x' does not exist in
    # '000...0'"), so absence only counts once the sha is proven to be a commit here (#22742).
    if "does not exist in" in out.stderr or "exists on disk, but not in" in out.stderr:
        _commit(root, sha, "the base")
        return None
    raise BaseUnavailable(f"cannot read {rel} at the base {sha[:10]}: {out.stderr.strip()}")


class _ModuleConstants(ast.NodeTransformer):
    """Replaces a name with the module-level string constant it was assigned, so ``{KEY: 1}`` reads."""

    def __init__(self, tree: ast.Module) -> None:
        self.values = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for target in node.targets
            if isinstance(target, ast.Name)
        }

    def visit_Name(self, node: ast.Name) -> ast.AST:
        return ast.Constant(self.values[node.id]) if node.id in self.values else node


def literal_in(source: str, name: str) -> object:
    """The literal assigned to module-level *name* in *source* (``NAME = {...}``, annotated, or ``frozenset({...})``).

    A table may key its entries by a module-level string constant (``PINS = {NAMED: 24}``).
    """
    tree = ast.parse(source)
    constants = _ModuleConstants(tree)
    for node in tree.body:
        targets = (
            node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        )
        if any(isinstance(t, ast.Name) and t.id == name for t in targets) and node.value is not None:
            value = constants.visit(node.value)
            if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "frozenset" and len(value.args) <= 1:
                return frozenset(ast.literal_eval(value.args[0]) if value.args else ())
            return ast.literal_eval(value)
    raise BaseHasNoTable(f"no literal {name} = ... in the base source")


def base_file_present(root: Path, rels: tuple[str, ...]) -> bool:
    """Whether the base has any of *rels*; False means the ratchet itself is new at this head (#21573).

    An empty table in a file the base has is present: its comparison must still run.
    """
    sha = base_commit(root)
    return any(base_text(root, rel, sha) is not None for rel in rels)


def base_table(root: Path, rels: tuple[str, ...], name: str, *, absent_as_empty: bool = False) -> Any:
    """The literal *name* at the base: the ratchet's reference.

    *rels* is the table's path, then any path it had before a move; the first one the base has
    is read. A base with none of them gives ``{}``, so every entry reads as an addition.

    A base file that exists but has no *name* table raises :class:`BaseHasNoTable`; with
    *absent_as_empty* it gives ``{}`` instead, so a table introduced by this change is compared
    against nothing and every entry reads as a rise. Every other failure still raises.
    """
    sha = base_commit(root)
    src = next((s for s in (base_text(root, rel, sha) for rel in rels) if s is not None), None)
    if src is None:
        return {}
    try:
        return literal_in(src, name)
    except BaseHasNoTable:
        if absent_as_empty:
            return {}
        raise


def added_entries(current: frozenset[str], base: Any) -> list[str]:
    """Exemption-list members the base does not have; ``{}`` from `base_table` makes them all additions."""
    return sorted(current - set(base))


def keys_added_over_base(root: Path, rel: str, name: str, current: Any) -> list[str]:
    """Keys of *current* that *rel*'s ``name`` table at the base lacks (#18101).

    A base without the file or without the table is that ledger being introduced, so nothing counts as
    added; a base that has the table, even empty, freezes it: every new key is an addition.
    """
    if base_text(root, rel) is None:
        return []
    try:
        base = base_table(root, (rel,), name)
    except BaseHasNoTable:
        return []
    return sorted(set(current) - set(base))


def raised_known_entries(now: dict[str, int], base: dict[str, int]) -> dict[str, tuple[int, int]]:
    """Entries the base already had that rose, ``{key: (base value, now)}``; a key the base lacks is ignored.

    The convention for pins kept in a test file: "a measure the base did not have starts at its first
    measurement" (#20004). A separate test pins every key to the real measurement, so a new key is already
    tied to reality; this comparison only guards the keys that existed. Where an added entry must be refused,
    use :func:`raised_entries`.
    """
    return {k: (base[k], v) for k, v in now.items() if k in base and v > base[k]}


def raised_entries(now: dict[str, int], base: dict[str, int]) -> dict[str, tuple[int | None, int]]:
    """Entries that rose against the base, ``{key: (base value or None if new, now)}``."""
    return {k: (base.get(k), v) for k, v in now.items() if k not in base or v > base[k]}


def base_tree_texts(root: Path, prefix: str, sha: str | None = None) -> dict[str, str]:
    """``{path: text}`` for every file under *prefix* at the base (or at *sha*), in two git calls."""
    sha = sha or base_commit(root)
    listing = _git(root, "ls-tree", "-r", "-z", "--name-only", sha, "--", prefix)
    if listing.returncode != 0:
        raise BaseUnavailable(f"cannot list {prefix} at the base {sha[:10]}: {listing.stderr.strip()}")
    paths = [p for p in listing.stdout.split("\0") if p]
    if not paths:
        return {}
    batch = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input="".join(f"{sha}:{p}\n" for p in paths).encode("utf-8"),
        capture_output=True,
        timeout=120,
        env=scrubbed_git_env(),
    )
    if batch.returncode != 0:
        raise BaseUnavailable(f"cannot read {prefix} at the base {sha[:10]}: {batch.stderr.decode(errors='replace')}")
    texts, data, pos = {}, batch.stdout, 0
    for path in paths:
        header_end = data.index(b"\n", pos)
        header = data[pos:header_end].split()
        if len(header) < 3 or header[1] != b"blob":
            raise BaseUnavailable(f"unexpected object for {path} at the base: {data[pos:header_end]!r}")
        size = int(header[2])
        texts[path] = data[header_end + 1 : header_end + 1 + size].decode("utf-8", errors="replace")
        pos = header_end + 1 + size + 1
    return texts


def _lines(data: bytes) -> int:
    """Line count with exactly ``tools.lint._file_size_guard.count_lines``' semantics (universal newlines)."""
    return sum(1 for _ in io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


def base_line_counts(root: Path, rels: list[str], sha: str | None = None) -> dict[str, int | None]:
    """``{path: line count at the base}``, ``None`` for a path the base did not have (#19673).

    One ``git cat-file --batch`` call. Fails closed: an unreadable base, an object that is not a
    blob, or content that does not decode raises :class:`BaseUnavailable`; none reads as "absent".
    """
    sha = _commit(root, sha, "base sha") if sha else base_commit(root)
    if not rels:
        return {}
    batch = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input="".join(f"{sha}:{p}\n" for p in rels).encode("utf-8"),
        capture_output=True,
        timeout=120,
        env=scrubbed_git_env(),
    )
    if batch.returncode != 0:
        raise BaseUnavailable(f"cannot read the base {sha[:10]}: {batch.stderr.decode(errors='replace').strip()}")
    counts: dict[str, int | None] = {}
    data, pos = batch.stdout, 0
    for path in rels:
        header_end = data.index(b"\n", pos)
        header = data[pos:header_end].split()
        if header[-1:] == [b"missing"]:
            counts[path] = None
            pos = header_end + 1
            continue
        if len(header) < 3 or header[1] != b"blob":
            raise BaseUnavailable(f"unexpected object for {path} at the base: {data[pos:header_end]!r}")
        size = int(header[2])
        try:
            counts[path] = _lines(data[header_end + 1 : header_end + 1 + size])
        except UnicodeDecodeError as exc:
            raise BaseUnavailable(f"{path} at the base {sha[:10]} does not decode as UTF-8: {exc}") from exc
        pos = header_end + 1 + size + 1
    return counts


Allowances = dict[str, tuple[int, int, str, str]]  # path -> (max_lines, base_at_approval, reason, approver)


def _growth_verdict(rel: str, head: int | None, then: int | None, ceiling: int, limit: int) -> str | None:
    """Reason file *rel* breaks the growth gate (*limit* = ``max_lines`` or its allowance cap), or None."""
    if then is None:
        return "not at the base: a new file is never grandfathered -- split it (renamed? move its entry in the table)"
    if head is None:
        return "could not be read at HEAD, so it was never measured"
    if head > max(limit, min(ceiling, then)):
        return f"{head} lines at HEAD, over max(limit {limit}, min(ceiling {ceiling}, base {then}))"
    return None


def growth_over_base(
    root: Path,
    ceilings: dict[str, int],
    sha: str | None = None,
    allowances: Allowances | None = None,
    *,
    max_lines: int,
) -> dict[str, str]:
    """Files breaking ``lines(F@HEAD) <= max(max_lines, min(ceiling[F], lines(F@base)), allowance[F])`` (#19673).

    The committed ceiling is a down-only upper bound; the base blob is the tight gate, so a PR that
    shrinks a grandfathered file needs no edit to the shared table. A file the base did not have is
    blocked outright (a new file never earns an exemption), and an unreadable head file is a finding,
    not a skip. An entry git no longer tracks (deleted or moved, #22759) is skipped: the bot drops it, and a
    moved file's new path is not in the table, so it is ruled on as an unlisted file.
    *root* is the checkout whose working tree is HEAD. *max_lines* is the calling gate's own
    ``MAX_LINES``: a file at or under it is compliant whatever stale entry remains (#22748). *allowances*
    (path -> (max_lines, base_at_approval, reason, approver)) is an ABSOLUTE cap for a listed file: the limit
    is ``max(max_lines, min(ceiling, base), cap)``, so once the base reaches the cap nothing more may grow.
    """
    from tools.lint._file_size_guard import count_lines, untracked_among  # noqa: PLC0415 - keeps this module light

    names = sorted(ceilings)
    base, gone = base_line_counts(root, names, sha), untracked_among(root, names)  # gone: bot drops the entry
    cap = {rel: max(max_lines, (allowances or {}).get(rel, (0,))[0]) for rel in names}
    live = [r for r in names if r not in gone]
    verdicts = {r: _growth_verdict(r, count_lines(root / r), base[r], ceilings[r], cap[r]) for r in live}
    return {rel: why for rel, why in verdicts.items() if why}


def stale_allowances(allowances: Allowances, ceilings: dict[str, int], base_counts: dict[str, int | None]) -> list[str]:
    """Allowance paths nothing needs any more: ``min(ceiling, lines(F@base)) >= cap`` (single-use).

    Growth is bounded by ``min(ceiling, base)`` (#22760), so a ceiling at or above the cap does not
    cover the entry while the base is still below the cap: deleting it would fail ``growth_over_base``.
    Pre-commit's ``FileSizeGuard.verdict`` uses ``max(ceiling, cap)``, so the ceiling must reach the cap
    too. *base_counts* is :func:`base_line_counts` (``None`` = absent at base, never stale). Advisory.
    """
    reach = {rel: min(ceilings.get(rel, 0), base_counts.get(rel) or 0) for rel in allowances}
    return [rel for rel in sorted(allowances) if reach[rel] >= allowances[rel][0]]
