#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Re-pin every stale reach floor mid-window in one command (#19282).

A reach floor goes stale when the tree outgrows it (repo_tests/_reach.py ``Reach.staleness``).
Merge trains enforce staleness (``AUTOBOT_REACH_AUDIT=1``, set in ci.yml for train-* heads); this
script is how a train fixes it. It imports every guard, measures each floor-based declaration
against the live tree, and rewrites each stale literal ``floor=`` inside its ``declare(...)`` call
to the window's mid value, then re-measures to confirm the new floor is not stale.

Exit codes:
  0  nothing stale and every guard imported (or, writing, everything stale was re-pinned)
  1  stale floors remain (``--check``), or one could not be re-pinned automatically
  2  some guard failed to import, so its floor was NOT measured -- never reported as clean

A literal floor the base can compute is removed instead of re-pinned (#19676): the guard is on the base now, so the
floor is ``base population - skips - growth`` and has no constant to go stale again. A pin is removed only once the
computed floor reaches it (#23582), so no floor is lowered; until then it is a lower bound and is not stale (#23800).
For the ``NAME`` form the ``floor=`` line goes, and the constant with it unless other code still reads it (#22806).
Guards in ``repo_tests._reach_base.PINNED_BY_DESIGN`` keep theirs.

A floor is a literal integer or a bare ``NAME`` bound once at module level to a literal integer; for the
``NAME`` form the constant's own line is the one edited (#22806). Anything else (an expression, a name
bound twice or to a computation, a name shared by several declarations, a constant in another module) is
reported as a ``NOTE`` and left for a human; it fails the job only when that floor is stale.

An existing comment on the floor line is kept, except the measurement of a ``# mid-window: ...`` comment,
which is refreshed (a note after its first ``; `` is kept, #22197), and a free-form comment that states a
population (``measured 1525``), which is replaced by the stamp so no comment keeps the old number (#22108).

Usage:
    python scripts/repin_reach_floors.py           # re-pin every stale floor
    python scripts/repin_reach_floors.py --check   # report only
    python scripts/repin_reach_floors.py --check --changed-since origin/main
        # a stale floor in a guard this branch did not touch reads BASE-STALE and does not fail (#20050)
    python scripts/repin_reach_floors.py --check --changed-since origin/main --head <sha> --changed-only
        # the pre-push form (#21329): only guards changed in origin/main...<sha> are measured at all
"""

from __future__ import annotations

import argparse
import ast
import configparser
import dataclasses
import inspect
import re
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))


def import_roots() -> list[str]:
    """The ``pythonpath`` of pytest.ini, the one list of where the guards' modules live."""
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(_ROOT / "pytest.ini", encoding="utf-8")
    return ini["pytest"]["pythonpath"].split()


def _declarations() -> tuple[list, dict[str, str]]:
    """(floor-based declarations, {module: import error}) after importing every guard."""
    # The paths pytest gives these modules: without them 14 could not import, so every local check
    # exited 2 and the pre-push gate could never record a pass (#20518).
    sys.path[1:1] = [str(_ROOT / root) for root in import_roots()]
    from repo_tests import reach_declarations_test as meta  # noqa: PLC0415 - imports every guard

    failures = dict(getattr(meta, "IMPORT_FAILURES", {}))
    # A computed floor (no ``floor=``, #19676) has no constant to re-pin.
    return [r for r in meta._declarations() if r.min_fraction is None and not r.computed], failures


def _is_declare(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "declare"


def _floor_node(source: str, name: str) -> ast.AST | None | bool:
    """The ``floor=`` value node of the ``declare("<name>", ...)`` call; None if no such call;
    False if the call has no ``floor=`` keyword."""
    for node in ast.walk(ast.parse(source)):
        if not _is_declare(node):
            continue
        if not (node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == name):
            continue
        floor = next((k.value for k in node.keywords if k.arg == "floor"), None)
        return floor if floor is not None else False
    return None


_NOT_LITERAL = "floor is not a literal integer"


def _assigns(stmt: ast.stmt, ref: str) -> bool:
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
    return len(targets) == 1 and isinstance(targets[0], ast.Name) and targets[0].id == ref


def _constant_stmt(source: str, ref: str) -> tuple[ast.stmt | None, str]:
    """The module-level ``ref = <int>`` statement; (None, why) unless there is exactly one, bound to an integer."""
    found = [s for s in ast.parse(source).body if _assigns(s, ref)]
    if len(found) != 1:
        return None, f"{ref} has {len(found)} module-level assignments"
    value = getattr(found[0], "value", None)
    if not (isinstance(value, ast.Constant) and type(value.value) is int):
        return None, f"{ref} is not bound to a literal integer"
    return found[0], ""


def _floor_users(source: str, ref: str) -> int:
    """How many ``declare(...)`` calls take ``floor=<ref>``: more than one and a re-pin would move them all."""
    floors = (k.value for n in ast.walk(ast.parse(source)) if _is_declare(n) for k in n.keywords if k.arg == "floor")
    return sum(isinstance(v, ast.Name) and v.id == ref for v in floors)


def _int_literal(source: str, name: str) -> tuple[ast.Constant | None, str]:
    """The integer literal that holds *name*'s floor (the ``floor=`` value, or its constant's value); (None, why)."""
    node = _floor_node(source, name)
    if node is None:
        return None, "declare() call not found"
    if node is False:
        return None, "declare() call has no floor= keyword"
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node, ""
    if not isinstance(node, ast.Name):
        return None, f"{_NOT_LITERAL} -- re-pin by hand"
    stmt, why = _constant_stmt(source, node.id)
    if stmt is None:
        return None, f"{_NOT_LITERAL}: {why} -- re-pin by hand"
    if _floor_users(source, node.id) > 1:
        return None, f"{_NOT_LITERAL}: {node.id} is the floor of several declarations -- re-pin by hand"
    return stmt.value, ""


_STAMP = re.compile(r"#\s*mid-window:[^;\n]*")
_REFERENCE = re.compile(r"#\d+|\d{4}-\d{2}-\d{2}")


def states_population(comment: str) -> bool:
    """True when a free-form floor comment carries a number that is not an issue reference or a date (#22108)."""
    return bool(re.search(r"\d", _REFERENCE.sub("", comment)))


def _with_stamp(tail: str, stamp: str) -> str:
    """*tail* (the floor value to end of line) with its comment's population refreshed to *stamp* (#22108).

    A ``# mid-window:`` measurement is refreshed and the note after its first ``; `` kept (#22197). A free-form
    comment that states a population would go stale, so it is replaced by the stamp; one that states none is kept.
    """
    if _STAMP.search(tail):
        return _STAMP.sub(stamp, tail, count=1)
    hash_at = tail.find("#")
    if hash_at < 0:
        return tail.rstrip("\n") + f"  {stamp}\n"
    if not states_population(tail[hash_at:]):
        return tail
    return tail[:hash_at] + stamp + ("\n" if tail.endswith("\n") else "")


def repin_source(source: str, name: str, mid: int, count: int, low: int, high: int) -> tuple[str, str]:
    """*source* with *name*'s floor integer (the literal, or its constant's value) set to *mid*; (source, status)."""
    node, why = _int_literal(source, name)
    if node is None:
        return source, why
    # ast columns are UTF-8 BYTE offsets, and only bytes.splitlines breaks lines where ast does (\n, \r, \r\n).
    lines = source.encode("utf-8").splitlines(keepends=True)
    row = node.lineno - 1
    head = lines[row][: node.col_offset].decode("utf-8")
    new_line = head + str(mid) + lines[row][node.end_col_offset :].decode("utf-8")
    stamp = f"# mid-window: population {count}, window ({low}, {high})"
    new_line = head + _with_stamp(new_line[len(head) :], stamp)
    lines[row] = new_line.encode("utf-8")
    return b"".join(lines).decode("utf-8"), "re-pinned"


def _source_file(reach) -> Path | None:
    """The file whose source holds this declaration's ``declare(`` call."""
    module = sys.modules.get(getattr(reach.discover, "__module__", ""))
    candidates = [Path(inspect.getsourcefile(module))] if module else []
    candidates += sorted(_ROOT.glob("repo_tests/*.py"))
    for path in candidates:
        if _floor_node(path.read_text(encoding="utf-8"), reach.name) is not None:
            return path
    return None


def _repin(reach) -> str:
    """Re-pin one stale declaration in its source; returns a one-line result."""
    low, high, mid = reach.window(_ROOT)
    count = len(reach.population(_ROOT))
    path = _source_file(reach)
    if path is None:
        return f"SKIP  {reach.name}: declare() call not found"
    new, status = repin_source(path.read_text(encoding="utf-8"), reach.name, mid, count, low, high)
    if status != "re-pinned":
        return f"SKIP  {reach.name}: {status} ({path.relative_to(_ROOT)})"
    if dataclasses.replace(reach, pinned_floor=mid).staleness(_ROOT) is not None:
        return f"SKIP  {reach.name}: the mid-window value {mid} is still stale -- check skips=/growth="
    path.write_text(new, encoding="utf-8")
    # The line of the floor value just rewritten, so a reader (the re-pin workflow's proof table) cites it
    # without searching for the number, which a file can repeat.
    line = _floor_node(new, reach.name).lineno
    return f"PIN   {reach.name}: floor -> {mid} (population {count}) in {path.relative_to(_ROOT)}:{line}"


_FLOOR_LINE = re.compile(r"^\s*floor=\d+,?\s*(#.*)?$")
_FLOOR_NAME_LINE = re.compile(r"^\s*floor=[A-Za-z_]\w*,?\s*(#.*)?$")


def _own_line(lines: list[bytes], node: ast.AST, pattern: re.Pattern) -> bool:
    """True when *node* is the whole ``floor=...`` line, so deleting the line deletes only the keyword."""
    return node.lineno == node.end_lineno and bool(pattern.match(lines[node.lineno - 1].decode("utf-8").rstrip("\r\n")))


def _owns_its_lines(source: str, stmt: ast.stmt) -> bool:
    """True when no other module-level statement starts or ends on the lines *stmt* spans (``A = 1; B = 2`` fails)."""
    where = (stmt.lineno, stmt.col_offset, stmt.end_lineno, stmt.end_col_offset)
    return not any(
        (o.lineno, o.col_offset, o.end_lineno, o.end_col_offset) != where
        and o.lineno <= stmt.end_lineno
        and stmt.lineno <= o.end_lineno
        for o in ast.parse(source).body
    )


def _drop_unused_constant(source: str, ref: str) -> tuple[str, str]:
    """*source* without the module-level ``ref = <int>`` (and the ``#:`` lines above it) once nothing reads it.

    The second item is a note when the constant stays for a reason a human must settle, else ``""``.
    """
    names = (n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load))
    if any(n.id == ref for n in names):
        return source, ""
    stmt, _ = _constant_stmt(source, ref)
    if stmt is None:
        return source, ""
    if not _owns_its_lines(source, stmt):
        return source, f"{ref} shares its line with other code and is kept -- remove it by hand"
    lines = source.encode("utf-8").splitlines(keepends=True)
    first = stmt.lineno - 1
    while first and lines[first - 1].lstrip().startswith(b"#:"):
        first -= 1
    del lines[first : stmt.end_lineno]
    return b"".join(lines).decode("utf-8"), ""


def unpin_source(source: str, name: str, *, keep_constant: bool = False) -> tuple[str, str]:
    """*source* with the ``floor=`` line of *name*'s ``declare(...)`` call removed (#19676).

    For ``floor=NAME`` (#22806) the constant goes too unless code still reads it: another reference in the
    file, or *keep_constant* (another module imports it).
    """
    node = _floor_node(source, name)
    ref = node.id if isinstance(node, ast.Name) else None
    if ref:
        stmt, why = _constant_stmt(source, ref)
        if stmt is None:
            return source, f"{_NOT_LITERAL}: {why} -- unpin by hand"
    elif not (isinstance(node, ast.Constant) and type(node.value) is int):
        return source, f"{_NOT_LITERAL} -- unpin by hand"
    lines = source.encode("utf-8").splitlines(keepends=True)
    if not _own_line(lines, node, _FLOOR_NAME_LINE if ref else _FLOOR_LINE):
        return source, "floor= shares its line with other code -- unpin by hand"
    del lines[node.lineno - 1]
    new = b"".join(lines).decode("utf-8")
    if not ref or keep_constant:
        return new, "unpinned"
    new, note = _drop_unused_constant(new, ref)
    return new, f"unpinned (NOTE: {note})" if note else "unpinned"


def _imported_elsewhere(path: Path, source: str, name: str) -> bool:
    """True when a ``floor=NAME`` constant is named in another file that also names this module (an import)."""
    node = _floor_node(source, name)
    if not isinstance(node, ast.Name):
        return False
    word = re.compile(rf"\b{re.escape(node.id)}\b")
    for top in ("repo_tests", "tools", "scripts"):
        for other in (_ROOT / top).rglob("*.py"):
            text = other.read_text(encoding="utf-8", errors="replace") if other != path else ""
            if path.stem in text and word.search(text):
                return True
    return False


def _unpin(reach) -> str | None:
    """Drop a floor the base can compute (#19676); None when the pin stays.

    A pin is only ever there because the guard was new in its PR. Once the base declares it, the floor is
    ``base population - skips - growth`` and the literal can only go stale, which is what turned main red.
    A pin is removed only once the computed floor reaches it (#23582), so no floor is lowered. A guard in
    ``PINNED_BY_DESIGN``, one the base cannot measure, one whose computed floor would be zero or less, or one
    whose computed floor is below its pin keeps its pin.
    """
    from repo_tests._ratchet_base import BaseUnavailable  # noqa: PLC0415 - _ROOT is on the path only from here
    from repo_tests._reach_base import PINNED_BY_DESIGN, base_population  # noqa: PLC0415

    if reach.name in PINNED_BY_DESIGN:
        return None
    try:
        computed = base_population(reach) - reach.skips - reach.growth
    except BaseUnavailable:
        return None  # new in this commit: pinned until it lands
    path = _source_file(reach)
    if computed <= 0 or computed < reach.pinned_floor or path is None:
        return None
    source = path.read_text(encoding="utf-8")
    new, status = unpin_source(source, reach.name, keep_constant=_imported_elsewhere(path, source, reach.name))
    where = path.relative_to(_ROOT)
    if not status.startswith("unpinned"):
        return f"NOTE  {reach.name}: {status} ({where})"
    line = _floor_node(source, reach.name).lineno
    path.write_text(new, encoding="utf-8")
    note = status.removeprefix("unpinned")
    return f"UNPIN {reach.name}: floor={reach.pinned_floor} removed, computed from the base{note} in {where}:{line}"


def _unpin_all(declarations: list) -> set[str]:
    """Unpin every declaration whose floor the base can compute; print each result, return the names unpinned."""
    results = {r.name: line for r in declarations if (line := _unpin(r))}
    print("\n".join(results.values()))
    return {name for name, line in results.items() if line.startswith("UNPIN")}


def _stale_floors(declarations: list, *, unpin: bool) -> list:
    """(declaration, why) for each stale floor; with *unpin*, the floors the base can compute are removed first."""
    gone = _unpin_all(declarations) if unpin else set()
    return [(r, why) for r in declarations if r.name not in gone and (why := r.staleness(_ROOT))]


def only_floor_lines(diff: str) -> bool:
    """True when a unified diff changes nothing but ``floor=`` lines (#19673)."""
    changed = [line[1:] for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")]
    return bool(changed) and all(_FLOOR_LINE.match(line) for line in changed)


def _changed_files(ref: str, head: str = "HEAD") -> set[str] | None:
    """Paths *head* (default HEAD) changed since it left *ref*, not counting a change only to floor pins.

    None if git could not say. A repin alone doesn't make a guard the branch's (#19673): counted, one
    repin put the file in the diff, the next growth on the base read as this branch's, and the gate
    demanded another repin. Each of those edits one line every other PR edits too.
    """
    from autobot_shared.paths import scrubbed_git_env  # noqa: PLC0415 - _ROOT is on the path only from here

    done = subprocess.run(
        ["git", "diff", "--name-only", f"{ref}...{head}"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=scrubbed_git_env(),
    )
    if done.returncode != 0:
        return None
    changed = set(done.stdout.split())
    for path in sorted(p for p in changed if p.startswith("repo_tests/")):
        one = subprocess.run(
            ["git", "diff", "-U0", f"{ref}...{head}", "--", path],
            cwd=_ROOT,
            capture_output=True,
            text=True,
            check=False,
            env=scrubbed_git_env(),
        )
        if one.returncode == 0 and only_floor_lines(one.stdout):
            changed.discard(path)
    return changed


def _not_this_branch(reach, changed: set[str] | None) -> bool:
    """True when the branch left this guard alone, so tree growth on the base made it stale (#20050).

    Merge trains still enforce it (``AUTOBOT_REACH_AUDIT``) and repin it. When that cannot be shown,
    the floor counts as this branch's: an unknown never lets a stale floor through.
    """
    if changed is None:
        return False
    path = _source_file(reach)
    return path is not None and path.relative_to(_ROOT).as_posix() not in changed


def _repin_all(stale: list) -> list:
    """Re-pin each stale floor; print one line each, then a ``STALE`` line for every floor still stale (#22806).

    ``STALE`` is the only line the workflow turns into an error: a ``SKIP`` or ``NOTE`` alone never fails the job.
    """
    results = [_repin(r) for r, _ in stale]
    print("\n".join(results))
    left = [(s, line) for s, line in zip(stale, results) if not line.startswith("PIN")]
    for (reach, why), line in left:
        print(f"STALE {reach.name}: {why.splitlines()[0]} -- {line.partition(': ')[2]}")
    return [s for s, _ in left]


def _import_reason(error: object) -> str:
    lines = str(error).strip().splitlines()
    return lines[-1] if lines else "unknown"


def _report_import_failures(failures: dict[str, str]) -> None:
    print(
        f"ERROR: {len(failures)} guard module(s) failed to import, so their floors were NOT "
        f"measured: {', '.join(sorted(failures))}",
        file=sys.stderr,
    )
    for module, error in sorted(failures.items()):
        print(f"  {module}: {_import_reason(error)}", file=sys.stderr)
    print(
        "  A package CI puts on its path or installs is missing here. Those floors are measured in CI's "
        "train audit; nothing to do locally unless you changed one of those guards.",
        file=sys.stderr,
    )


def _only_changed(declarations: list, changed: set[str] | None) -> list:
    """The guards the branch changed, so the others are never measured (#21329); all of them when git cannot say."""
    return [r for r in declarations if not _not_this_branch(r, changed)]


def _report_check(stale: list, changed: set[str] | None) -> list:
    """``--check``: print each stale floor (``BASE-STALE`` if the branch left the guard alone); return this branch's."""
    mine = []
    for reach, why in stale:
        if _not_this_branch(reach, changed):
            print(f"BASE-STALE {reach.name}: {why.splitlines()[0]}")
        else:
            print(f"STALE {reach.name}: {why.splitlines()[0]}")
            mine.append((reach, why))
    return mine


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="report stale floors; change nothing")
    parser.add_argument("--changed-since", metavar="REF", help="with --check: judge only guards changed since REF")
    parser.add_argument("--head", default="HEAD", metavar="REF", help="with --changed-since: the tip (default HEAD)")
    parser.add_argument("--changed-only", action="store_true", help="with --check --changed-since: measure only those")
    args = parser.parse_args(argv)
    if args.changed_only and not (args.check and args.changed_since):
        parser.error("--changed-only needs --check and --changed-since")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    from repo_tests.machine_slot import wait_for_machine_slot  # noqa: PLC0415 - _ROOT is on the path only from here

    wait_for_machine_slot()
    declarations, failures = _declarations()
    if failures:
        _report_import_failures(failures)
    changed = _changed_files(args.changed_since, args.head) if args.check and args.changed_since else None
    if args.changed_only:
        declarations = _only_changed(declarations, changed)
    stale = _stale_floors(declarations, unpin=not args.check)
    stale = _report_check(stale, changed) if args.check else _repin_all(stale)
    if failures:
        return 2
    if stale:
        print(f"{len(stale)} stale floor(s) remain. Fix with: python scripts/repin_reach_floors.py")
        return 1
    print("No stale reach floors.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
