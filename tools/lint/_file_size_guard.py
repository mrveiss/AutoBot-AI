# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One file-size guard core for the Python, shell and frontend gates (#18954).

``scripts/check_{python,shell,frontend}_file_size.py`` were one guard written
three times: ``count_lines``, ``normalise``, ``unmeasured``, the three-way
ceiling ``verdict``, the tree walk, ``audit_ceilings``, ``run_audit`` and the
staged-path check, each pasted with a different extension. This module holds
the single implementation; each script keeps only its *configuration* (the
``MAX_LINES`` / ``KNOWN_LARGE`` / ``EXCLUDED_PREFIXES`` / floor constants, the
git globs, the wording of the clean-run summary) and its CLI.

The ratchet semantics: grandfathered files may not grow past their ceiling, and a file that
cannot be read is a violation and never a skip. A file *under* its ceiling passes (#19673), and so
does one that shrank to the limit or below (#22748): the tight gate is the merge base, in the
ratchet tests (``repo_tests/_ratchet_base.py``), so a shrinking PR never edits the shared table.
The post-merge bot (``.github/workflows/repin-size-ceilings.yml``) runs ``--repin-ceilings`` on
main: it lowers each recorded ceiling and drops each entry whose file is compliant. They are
documented once in each script's module docstring.

``FileSizeGuard`` reads its configuration from the *live namespace of the
script that owns it* on every call, not from a snapshot taken at import. That
is what lets the ratchet tests keep monkeypatching ``KNOWN_LARGE``,
``repo_root``, ``audit_ceilings`` or ``tracked_*_files`` on the script module
and have the shared logic see the substitution.

Plain stdlib logging, deliberately (#1082): this runs inside bare pre-commit
hooks, where ``autobot_shared.logging_manager`` would drag config loading onto
every commit.
"""

from __future__ import annotations

import argparse
import importlib.util
import pathlib
import re
import subprocess  # nosec B404  # fixed argv, no shell, no caller input
from collections.abc import MutableMapping
from typing import Any

from autobot_shared.paths import project_root, scrubbed_git_env
from tools.lint._scan_helpers import configure_logging


def normalise(path: str) -> str:
    """Forward-slash repo-relative form used as the KNOWN_LARGE key."""
    return str(path).replace("\\", "/")


def count_lines(path: pathlib.Path) -> int | None:
    """Line count for *path*, or None when it cannot be read.

    ``UnicodeDecodeError`` is not an ``OSError`` and is raised lazily while the
    generator below is consumed, still inside this ``try`` -- one undecodable
    file must not crash the whole audit.
    """
    try:
        with path.open(encoding="utf-8") as handle:
            return sum(1 for _ in handle)
    except (OSError, UnicodeDecodeError):
        return None


def unmeasured(rel: str) -> str:
    """Violation message for a path that could not be read at all.

    ``count_lines`` returns None for "missing", "unreadable", "not a file" and
    "not UTF-8" alike. That is a finding on every path: exit 0 is only entitled
    to mean *within the limit*, and a file never opened has not earned that
    (#14975).
    """
    return (
        f"{rel}: could not be read, so its size was never measured. This is not "
        "a size violation — check the path, its permissions, whether it is a "
        "broken symlink, and whether it decodes as UTF-8. An unmeasured file "
        "is not a passing one."
    )


def _load_data_table(script_file: str, data_module: str, name: str, default: Any) -> Any:
    """*name* from the data module beside *script_file*, loaded by path; *default* when absent."""
    path = pathlib.Path(script_file).resolve().parent / data_module
    spec = importlib.util.spec_from_file_location(f"_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, name, default)


def load_known_large(script_file: str, data_module: str) -> dict[str, int]:
    """Load ``KNOWN_LARGE`` from the data module beside *script_file*, by path.

    By path rather than ``import`` so it still resolves when the script is
    loaded through ``importlib.util`` (as the ratchet tests do) and not only
    when run directly.
    """
    return _load_data_table(script_file, data_module, "KNOWN_LARGE", None)


def load_growth_allowance(script_file: str, data_module: str) -> dict[str, tuple[int, int, str, str]]:
    """``GROWTH_ALLOWANCE`` (path -> (max_lines, base_at_approval, reason, approver)); ``{}`` if none."""
    return _load_data_table(script_file, data_module, "GROWTH_ALLOWANCE", {})


def git_tracked(root: pathlib.Path, globs: tuple[str, ...], excluded: tuple[str, ...]) -> list[str]:
    """In-scope, git-tracked paths matching *globs* under *root*, relative to it.

    Git-tracked so the walk can only see what pre-commit could have staged; a
    stray local file cannot masquerade as a repo file. *excluded* mirrors the
    script's own ``exclude:`` in ``.pre-commit-config.yaml``.
    """
    out = subprocess.run(  # nosec B603 B607  # fixed argv, no shell, no caller input
        ["git", "ls-files", *globs],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        # An inherited GIT_DIR outranks `cwd=` and would enumerate another
        # checkout's index while *root* names this one (#14896).
        env=scrubbed_git_env(),
    )
    return [line for line in out.stdout.splitlines() if line.strip() and not line.startswith(excluded)]


def untracked_among(root: pathlib.Path, rels: list[str]) -> set[str]:
    """The subset of *rels* git does not track under *root*: deleted or moved, as opposed to unreadable (#22759).

    Reuses :func:`git_tracked` (literal pathspecs, no second walker). A failed ``git ls-files`` raises, so a
    broken enumeration cannot read as "everything is gone".
    """
    if not rels:
        return set()
    tracked = set(git_tracked(root, tuple(f":(literal){rel}" for rel in rels), ()))
    return {rel for rel in rels if normalise(rel) not in tracked}


_ENTRY = re.compile(r'^(?P<head>\s*"(?P<rel>[^"]+)":\s*)(?P<n>\d+)(?P<tail>,?.*)$')


def repin_table(text: str, counts: dict[str, int | None], max_lines: int) -> tuple[str, int, int, list[str]]:
    """*text* with each ``"path": N`` ceiling lowered to its file's count, or dropped at/under *max_lines*.

    Returns (new text, lowered, dropped, paths it could not repin: unreadable, or no ``"path": N``
    line for them). Never raises a ceiling.
    """
    out: list[str] = []
    lowered = dropped = 0
    unread: list[str] = []
    matched: set[str] = set()
    for line in text.splitlines(keepends=True):
        match = _ENTRY.match(line.rstrip("\r\n"))
        count = counts.get(match.group("rel")) if match else None
        if match is not None:
            matched.add(match.group("rel"))
        if match is None or match.group("rel") not in counts:
            out.append(line)
        elif count is None:
            unread.append(match.group("rel"))
            out.append(line)
        elif count <= max_lines:
            dropped += 1
        elif count < int(match.group("n")):
            lowered += 1
            out.append(line.replace(match.group("head") + match.group("n"), match.group("head") + str(count), 1))
        else:
            out.append(line)
    unread += sorted(set(counts) - matched)  # e.g. single-quoted: reported, never silently skipped
    return "".join(out), lowered, dropped, unread


class FileSizeGuard:
    """The shared ratchet logic, configured by the owning script's namespace.

    *namespace* is the script's ``globals()``. It must hold the configuration
    (``MAX_LINES``, ``KNOWN_LARGE``, ``SELF_REL``,
    ``EXCLUDED_PREFIXES``, ``logger``, ``repo_root``) and the script-level
    bindings of the methods below under their historical names
    (``verdict``, ``audit_ceilings``, ``_scan_tracked_files``, ...), so a
    substitution made on the script is honoured by every caller.
    *floor_name* and *tracked_name* name the per-language reach-floor constant
    and tracked-file enumerator; *summary* is the clean-run log format.
    """

    def __init__(self, namespace: MutableMapping[str, Any], *, floor_name: str, tracked_name: str, summary: str):
        self._ns = namespace
        self._floor_name = floor_name
        self._tracked_name = tracked_name
        self._summary = summary

    def _get(self, name: str) -> Any:
        return self._ns[name]

    def export(self) -> None:
        """Bind the shared names into the owning script's namespace (the historical module surface).

        The ratchet tests and ``--audit-ceilings`` callers read ``verdict``, ``count_lines``,
        ``repo_root`` and the rest as attributes of each script, and substitute them there;
        this is the one place that surface is declared, rather than a block pasted per script.
        """
        self._ns.update(
            configure_logging=configure_logging,
            repo_root=project_root,
            count_lines=count_lines,
            normalise=normalise,
            unmeasured=unmeasured,
            _grandfathered_verdict=self.grandfathered_verdict,
            verdict=self.verdict,
            _vanished_entry_problem=self.vanished_entry_problem,
            _report_unmeasured=self.report_unmeasured,
            _scan_tracked_files=self.scan_tracked_files,
            audit_ceilings=self.audit_ceilings,
            _reach_breach_problem=self.reach_breach_problem,
            run_audit=self.run_audit,
            check_paths=self.check_paths,
        )

    def run(self, argv: list[str] | None, description: str, audit_help: str) -> int:
        """Entry point of the argparse gates: configure logging, then ``cli``."""
        self._get("configure_logging")(self._get("logger"))
        return self.cli(argv, description, audit_help)

    def run_plain(self, argv: list[str]) -> int:
        """Entry point of the flag-scan gate: either flag anywhere in *argv*, else rule on each path as given."""
        self._get("configure_logging")(self._get("logger"))
        if "--repin-ceilings" in argv:
            return self.repin_ceilings()
        if "--audit-ceilings" in argv:
            return self._get("run_audit")()
        findings = [self.rule_on(normalise(arg), pathlib.Path(arg)) for arg in argv]
        return self.emit([message for message in findings if message is not None])

    def grandfathered_verdict(self, rel: str, line_count: int, ceiling: int) -> str | None:
        """Violation message for a KNOWN_LARGE file, or None when it is at or under its ceiling."""
        if line_count > max(ceiling, self._get("MAX_LINES")):
            return (
                f"{rel}: {line_count} lines, over its recorded ceiling of {ceiling}. "
                "A grandfathered file may not grow — the exemption freezes the size "
                "it was granted for, it does not license more."
            )
        # Under the ceiling is NOT a failure (#19673), and neither is a file that shrank to the limit
        # or below (#22748): a shrinking PR must not edit this shared table. What stops the lines just
        # cut from being spent again is the merge-base gate in the ratchet tests
        # (head <= max(MAX_LINES, min(ceiling, the file at the base))); the post-merge bot
        # (`repin-size-ceilings.yml`) lowers the entry or
        # drops it once the file is compliant.
        return None

    def verdict(self, rel: str, line_count: int) -> str | None:
        """Violation message for *rel* at *line_count* lines, or None if acceptable."""
        ceiling = self._get("KNOWN_LARGE").get(normalise(rel))
        if ceiling is not None:
            capped = self._ns.get("GROWTH_ALLOWANCE", {}).get(normalise(rel), (0,))[0]
            return self._get("_grandfathered_verdict")(rel, line_count, max(ceiling, capped))
        max_lines = self._get("MAX_LINES")
        if line_count > max_lines:
            return (
                f"{rel}: {line_count} lines (max {max_lines}). Split it — do not add "
                f"a KNOWN_LARGE entry in {self._get('SELF_REL')}, which grandfathers what already "
                "existed and is not a way in for new files."
            )
        return None

    def vanished_entry_problem(self, rel: str, root: pathlib.Path) -> str:
        """Note for a KNOWN_LARGE entry the tracked-file walk never reached: informational, never a failure (#22759)."""
        return (
            f"{rel}: not found by the tracked-file walk under {root} — this entry "
            f"(ceiling {self._get('KNOWN_LARGE')[rel]}) names a file that moved or was deleted. "
            f"No edit to {self._get('SELF_REL')} is needed: the post-merge bot drops it. A moved file's new "
            "path is not grandfathered and is ruled on as an unlisted file."
        )

    def report_unmeasured(self, rel: str, seen: set[str], problems: list[str]) -> None:
        """Report a file that could not be read: SEEN but not REACHED (#14975).

        ``seen`` answers "did the walk find this path" (it did, so the
        ``KNOWN_LARGE - seen`` pass must not also call it moved-or-deleted);
        ``reached`` stays exclusive so an unmeasured file cannot prop up the
        floor check in ``run_audit`` without having been ruled on.
        """
        problems.append(self._get("unmeasured")(rel))
        seen.add(normalise(rel))

    def scan_tracked_files(self, root: pathlib.Path, tracked: list[str]) -> tuple[int, set[str], list[str]]:
        """Rule on every readable file in *tracked*. Returns (reached, seen, problems).

        ``reached`` counts files actually read off disk, not ``len(tracked)``:
        a file that cannot be opened must not inflate the floor check.
        """
        seen: set[str] = set()
        problems: list[str] = []
        reached = 0
        for rel in sorted(tracked):
            line_count = self._get("count_lines")(root / rel)
            if line_count is None:
                self._get("_report_unmeasured")(rel, seen, problems)
                continue
            reached += 1
            seen.add(normalise(rel))
            message = self._get("verdict")(rel, line_count)
            if message is not None:
                problems.append(message)
        return reached, seen, problems

    def audit_ceilings(self) -> tuple[int, list[str]]:
        """Rule on every in-scope tracked file, not just KNOWN_LARGE's keys (#14547).

        A dict-only scan can only re-check a file someone already added, so a
        file that grows past MAX_LINES without being added stays invisible to
        every run. Entries the walk never reaches are logged, not failed (#22759): a file git no longer
        tracks is absent, so the deleting PR needs no table edit and the bot drops the entry. An unreadable
        tracked file is in ``seen`` already and stays a finding.
        """
        root = self._get("repo_root")()
        tracked = self._get(self._tracked_name)(root)
        reached, seen, problems = self._get("_scan_tracked_files")(root, tracked)
        for rel in sorted(set(self._get("KNOWN_LARGE")) - seen):
            self._get("logger").info("%s", self._get("_vanished_entry_problem")(rel, root))
        return reached, problems

    def repin_counts(self, root: pathlib.Path, tracked: list[str]) -> dict[str, int | None]:
        """Per-entry length for the repin: 0 (so it is dropped) for a path git no longer tracks, else its read count.

        Absent from the tracked walk is not unreadable: a tracked file that cannot be read stays None (#22759).
        """
        present = {normalise(rel) for rel in tracked}
        count = self._get("count_lines")
        return {rel: count(root / rel) if normalise(rel) in present else 0 for rel in self._get("KNOWN_LARGE")}

    def repin_walk(self, root: pathlib.Path) -> list[str] | None:
        """The tracked walk, or None (after logging why) when it failed or reached too little to trust.

        A silent zero must never drop every entry: an empty or sub-floor walk, or a failed ``git ls-files``,
        means "the walk is broken", not "every file was deleted" (#22759).
        """
        logger = self._get("logger")
        try:
            tracked = self._get(self._tracked_name)(root)
        except (OSError, subprocess.CalledProcessError) as exc:
            logger.error("repin-ceilings: the tracked-file walk failed (%s); nothing dropped or lowered", exc)
            return None
        if not tracked or len(tracked) < self._get(self._floor_name):
            logger.error(
                "repin-ceilings: the tracked-file walk reached %d file(s), under the %s-file floor; "
                "nothing dropped or lowered",
                len(tracked),
                self._get(self._floor_name),
            )
            return None
        return tracked

    def repin_ceilings(self) -> int:
        """``--repin-ceilings``: rewrite the table's ints to the files' current lengths (#19673).

        Only the integer of an existing ``"path": N`` line changes, and only downward (never raises
        a ceiling); an entry whose file is at or under MAX_LINES, or that git no longer tracks (deleted or
        moved, #22759), is deleted. Comments, order and every other line stay byte-identical (line endings
        included). An entry whose tracked file cannot be read, or that has no ``"path": N`` line, is left
        alone and reported -- the audit rules on it. A failed or implausibly short walk drops nothing and
        returns 1.
        """
        root, table = self._get("repo_root")(), self._get("KNOWN_LARGE_FILE")
        tracked = self.repin_walk(root)
        if tracked is None:
            return 1
        counts = self.repin_counts(root, tracked)
        with table.open(encoding="utf-8", newline="") as handle:  # newline="": CRLF survives the rewrite
            original = handle.read()
        text, lowered, dropped, unread = repin_table(original, counts, self._get("MAX_LINES"))
        if text != original:
            with table.open("w", encoding="utf-8", newline="") as handle:
                handle.write(text)
        logger = self._get("logger")
        logger.info(
            "repin-ceilings: %d lowered, %d dropped, %d not repinned in %s", lowered, dropped, len(unread), table
        )
        for rel in unread:
            logger.warning(
                'repin-ceilings: %s was not repinned (unreadable file, or no `"path": N` line); untouched', rel
            )
        return 0

    def cli(self, argv: list[str] | None, description: str, audit_help: str) -> int:
        """The shared command line: ``--audit-ceilings``, ``--repin-ceilings``, else staged paths."""
        parser = argparse.ArgumentParser(description=description)
        parser.add_argument("--audit-ceilings", action="store_true", help=audit_help)
        parser.add_argument(
            "--repin-ceilings",
            action="store_true",
            help="lower each recorded ceiling to its file's length and drop entries at or under the limit (#19673)",
        )
        parser.add_argument("paths", nargs="*", help="staged files, as pre-commit passes them")
        args = parser.parse_args(argv)
        if args.repin_ceilings:
            return self.repin_ceilings()
        if args.audit_ceilings:
            return self._get("run_audit")()
        return self.check_paths(args.paths)

    def reach_breach_problem(self, reached: int) -> str:
        """The reach-breach finding, worded identically in all three gates (#17377)."""
        return (
            f"reach check: the tree walk reached {reached} tracked file(s), under the "
            f"{self._get(self._floor_name)}-file floor — it stopped covering the tree, so this "
            f"run's verdict covers almost nothing. Check EXCLUDED_PREFIXES in {self._get('SELF_REL')} "
            "and that `git ls-files` works from the repo root."
        )

    def run_audit(self) -> int:
        """``--audit-ceilings``: walk the tree, and assert the walk actually reached it.

        The reach breach is *collected* alongside the violations, not returned
        on: it explains the violations, so suppressing them hid the evidence of
        what the short walk missed.
        """
        reached, problems = self._get("audit_ceilings")()
        if reached < self._get(self._floor_name):
            problems.append(self._get("_reach_breach_problem")(reached))
        logger = self._get("logger")
        if problems:
            logger.error("%s", "\n".join(problems))
            return 1
        logger.info(self._summary, reached, len(self._get("KNOWN_LARGE")))
        return 0

    def rule_on(self, rel: str, path: pathlib.Path) -> str | None:
        """Finding for one staged path (unmeasured or over-limit), or None if it passes."""
        line_count = self._get("count_lines")(path)
        if line_count is None:
            return self._get("unmeasured")(rel)
        return self._get("verdict")(rel, line_count)

    def check_paths(self, paths: list[str]) -> int:
        """The commit path: rule on the staged files pre-commit passed in."""
        root = self._get("repo_root")()
        excluded = self._get("EXCLUDED_PREFIXES")
        findings: list[str] = []
        for raw in paths:
            rel = normalise(raw)
            if rel.startswith(excluded):
                continue
            message = self.rule_on(rel, root / rel)
            if message is not None:
                findings.append(message)
        return self.emit(findings)

    def emit(self, findings: list[str]) -> int:
        """Log *findings* at ERROR (this blocks a push) and return the exit code.

        ERROR, not INFO: logged below ``lastResort``'s WARNING threshold the
        finding would vanish on any path that never configured logging,
        leaving a hook that refuses the push and says nothing about why.
        """
        if findings:
            self._get("logger").error("%s", "\n".join(findings))
            return 1
        return 0
