# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for pre-commit-no-print-console (#1082, GH#14151 fail-closed guard).

Issue #14151: see pre-commit-no-direct-redis_test.py's module docstring for
the shared background. This hook's opening banner already references an
unbound color variable under `set -u` (independently closing the
"missing lib/_common.sh" case pre-fix), AND main() calls
`_self_test_strip_significant` before that banner, which already fails
closed if `lib/strip-significant.awk` (a second, sibling dependency) goes
missing — so, like no-direct-redis, only the git-failure path is the
genuine, newly-fixed defect here.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from autobot_shared.isolated_git import isolated_git_env

HOOK_PATH = Path(__file__).resolve().parent / "pre-commit-no-print-console"

# #14115 AC2: violations the hook finds over every tracked production file.
# Shrink-only -- see TestScanCostAndRepoWideResult for why a silent shrink is
# the bug this pins. Measured, not estimated; the issue's "50" was a staged
# subset, not the tree.
# 502 since #15193: the repo-root main.py redirect shim carries two print()
# calls whose text names a component path, so retargeting that path touched
# them and the changed-lines gate flagged both. print IS the mechanism there
# -- it is a deprecated stdout-only entry point -- so the two lines carry
# `# noqa: print` and the whole-repo count drops by exactly two.
# 499 since #14982: tools/lint/check_no_blocking_io_in_async.py was missing its
# executable bit, which blocked every commit touching autobot-backend/*.py.
# Restoring it surfaced three pre-existing print() calls in that file -- a lint
# tool reporting findings to a terminal, which is what print is for -- so they
# carry `# noqa: print` and the count drops by exactly three. The other ~22
# files under tools/lint/ share the shape and were NOT exempt from the hook's
# path allowlist; that gap was #15730.
# 444 since #15730: tools/lint/ (the substring match also covers the nested
# tools/lint/canonical/ package) joined the path allowlist next to
# code_analysis/ and ansible/ in get_staged_python_files(), on the same
# reasoning as code_analysis/ -- the directory's entire purpose is emitting
# findings to a terminal, so bare print() there is the mechanism, not a
# violation. The ~22 files #14982 identified carry 55 print() call sites
# between them (several files call print() more than once) -- measured by
# running this hook over tools/lint/ before the allowlist change, matching
# the whole-repo delta: 499 - 55 = 444.
# 443 since #15687 converted the sweep summary in
# scripts/check_ansible_file_references.py from the builtin to a module logger.
# Lowered in the same commit as the removal, per this test's own instruction:
# a drop is either a fix recorded here, or the scan silently losing reach.
# 359 since #16008: `scripts/` CLI ENTRY POINTS became exempt, so the drop is a
# change of POPULATION, not of tree -- 84 call sites that were violations are now
# outside the definition, and not one of them was fixed. Recording that distinction
# is the whole point: this test's own message offers only "they were fixed" or "the
# scan lost reach", and a third case read as either would be a bypass licensed by a
# number nobody could audit.
#
# The delta was MEASURED, not inferred: the pre-#16008 hook and the current one were
# each run over the same tracked `scripts/**/*.py` set, from the hooks directory so
# `lib/_common.sh` resolves for both. Old 84, new 0, and 443 - 84 = 359 exactly, so
# the whole drop is accounted for with no residue -- which is what rules out the
# second case, the scan quietly losing reach somewhere else.
#
# An earlier ESTIMATE of this delta said ~96, from 107 `print(` occurrences minus 11
# carrying noqa. It was wrong because a multi-line call reports as ONE violation
# spanning a line range, and some occurrences sit inside strings. A count of a proxy
# is not a count of the thing, and the ratchet is pinned to the thing.
# 322 since #16263: `pipeline-scripts/ci_dispatch_watchdog.py` routed its print()
# calls through its own `_emit` helper, the file's one stated exception to #1082,
# whose single print carries `# noqa: print`. That's a FIX, not a population change.
# MEASURED, not inferred: this test on #16263's own head (2eb2e1f715, job
# 103223385562) reported 322 against base's 359. The diff touches neither this hook,
# its lib, nor the pre-commit config; it deletes or renames no file; and every
# removed print()/console.* line is in that one file. So the whole drop of 37 is those
# call sites, with no residue for a lost-reach case to hide in. (The removed LINES
# number 40, which is the proxy the note above warns about.)
# 317 since #16540: `.claude/skills/claims-audit/generate_report.py` writes its CLI
# summary through sys.stdout instead of print(). MEASURED, not inferred: this test on
# #16558's head (python-suite shard 11/12, job 103601998828) reported 317 against 322,
# and the diff removes exactly 5 print() lines and adds none. A FIX, not a population change.
# 310 since #16318: pipeline-scripts/generate_env_docs.py and
# check_env_var_registry.py are CLI tools whose stdout/stderr IS their
# interface, the same #1082 allowance `scripts/` entry points and tools/lint/
# already carry -- their 7 print() call sites (2 multi-line, counted once
# each) now carry `# noqa: print` rather than a logger conversion. Diff verified
# to touch neither #16263's nor #16540's files, so the two chains combine cleanly:
# 317 - 7 = 310. Computed at 2d-vehicle assembly, not independently re-measured on
# the combined tree -- the vehicle's own CI run is that measurement.
# 308 since #16526/#16527: services/llm_service.py's module docstring carries a
# "Usage example::" block showing the REPL-style calls a caller would type
# (`print(response.content)`, `print(chunk, end="", flush=True)`) -- this hook
# scans line-by-line and cannot see that both sit inside a triple-quoted
# docstring, so it flagged them as real print() calls. Both now carry
# `# noqa: print`, same fix class as the #16263 entry above. MEASURED: running
# `bash pre-commit-no-print-console autobot-backend/services/llm_service.py`
# alone reports 0 violations post-fix (was 2), and no other tracked file
# changed in that PR's diff. Verified this PR's own diff never touches
# generate_report.py/generate_env_docs.py/check_env_var_registry.py (it only
# appeared to in a base-drift diff, not a real edit), so 310 - 2 = 308 combines
# cleanly with the chain above. Computed at 2d-vehicle assembly.
# 301 since #17395: the seven print() calls in
# `autobot-frontend/scripts/check-locale-completeness.py` now carry
# `# noqa: print -- a checker's report IS its stdout`. They are not fixed and
# not lost -- they are annotated. That script is a CI checker whose entire
# output IS its report ("lv.json: OK", "All locale files complete."), so print
# is the correct call there and the hook's documented noqa is the right
# mechanism.
#
# WHY THEY SURFACED AT ALL, since it explains why an i18n PR moved a print
# count: the hook scopes to CHANGED files. Those seven predate #17395 and sat
# unannotated because nothing had touched the file; parameterising it with
# `--locales` pulled the whole file into scope and every one of them became a
# reported violation at once.
#
# ATTRIBUTED BEFORE LOWERING, because a shrink this constant did not authorise
# is the scan losing a detection -- the opposite outcome with the same one-line
# fix. Measured by running the hook over both trees and diffing the sets:
#
#     merge-base 4333c47fb0   308 violations
#     this branch             301 violations
#     present at base, absent here    7  (all in check-locale-completeness.py)
#     present here, absent at base    0  (no new violations, nothing displaced)
#
# The mine-only count of 0 is the load-bearing half: had these been line-number
# shifts rather than suppressions, the same seven would have reappeared at new
# lines and the total would not have moved.
# #17623 re-measure: 300, after data/ left the scanned domain. The arithmetic
# does NOT close, and that is the finding rather than a rounding note:
#
#     declared before            301
#     minus the two data/ fixtures that left the domain    -2
#     expected                   298
#     MEASURED                   300
#
# The extra one is not from this branch -- no file it touches violates, and the
# 32 files it restores are yaml/json/config that this scan never reads. So the
# non-data population was already 300 while 301 was declared, i.e. base has been
# one violation short of its own pin. Nothing reported it because `python-suite`
# is SKIPPED on any PR that touches no python path, and reports `success` when it
# does (#16087) -- the same bypass that let a fixture path become a real file on
# `bf6ee5583`. Pinned to the measured number, not to the arithmetic.
_KNOWN_REPO_VIOLATIONS = 112  # #14812: -1, the Python SDK's quick start example returns its sessions instead of printing them, count measured by CI on the stack run; #12979: -21, the 21 print() lines of scripts/remove_orphaned_node.py (SLM, a command-line script) carry `# noqa: print`, count measured by CI on the stack run; #22340: -3, pipeline-scripts/check_i18n_plural_third_arg.py builds one report and prints it once, count measured by CI on the stack run; #19730: -1, coordination/shared_runtime_bag.py's docstring example logs instead of printing, count measured by CI on the stack run; #23785: -5, docs/examples/parallel_fleet_workflow.py logs instead of printing, derived from the diff (5 print() calls removed, none added); #17827: -1, web_fetch/site_mapper.py docstring example no longer prints, count measured by CI on the stack run; #20825: -82, formatting-only half of main-precommit-clean: 82 print() lines (77 in debug/debug_terminal_advanced.py, 5 in autobot-slm-frontend/scripts/extract-i18n.py) now carry the `# noqa: print` the scanner honours, derived from the diff (82 print lines removed, 82 re-added all with the marker); -28, main-precommit-clean reformat: 27 print() lines now carry the `# noqa: print` the scanner honours (scripts that are CLIs by design) and one multi-line print collapsed, count measured by CI on the PR guard lane; #21164: -7, the seven print() calls of pipeline-scripts/audit_unwired_trackers.py, count measured by CI on the PR's guard lane; train-94a (#20802): -20, measured on the merged tree; #19232: -1, measured on the merged tree; train-43: -3, measured on the merged tree; train-9c: -12, the tools/lint scripts #18470 moved onto the shared reporter (scanner unchanged); #17576: npu_pipeline/dispatcher.py's usage example no longer prints; #12771: web_fetch/fetcher.py's docstring example now logs instead


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=isolated_git_env())


def _init_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    return tmp_path


def test_blocks_print_call(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "bad.py").write_text('print("hi")\n', encoding="utf-8")
    _git(repo, "add", "bad.py")
    result = subprocess.run(["bash", str(HOOK_PATH)], cwd=repo, capture_output=True, text=True, env=isolated_git_env())
    assert result.returncode != 0, result.stdout + result.stderr
    assert "print(" in result.stdout


class TestStringStrippingSemantics:
    """#14115: the per-line `awk` strip is what stops a MENTION counting.

    The loop now tests the raw line with bash's own matcher before paying for
    that subprocess. Stripping only ever removes content, so a raw line with no
    candidate cannot produce one once stripped — but nothing covered that
    reasoning, so these pin the two behaviours the shortcut must preserve.
    """

    def test_a_print_inside_a_string_is_not_a_violation(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path)
        (repo / "mention.py").write_text('msg = "call print( ) if you must"\n', encoding="utf-8")
        _git(repo, "add", "mention.py")
        result = subprocess.run(
            ["bash", str(HOOK_PATH)], cwd=repo, capture_output=True, text=True, env=isolated_git_env()
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def test_a_noqa_comment_suppresses_a_real_call(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path)
        (repo / "noqa.py").write_text('print("allowed")  # noqa\n', encoding="utf-8")
        _git(repo, "add", "noqa.py")
        result = subprocess.run(
            ["bash", str(HOOK_PATH)], cwd=repo, capture_output=True, text=True, env=isolated_git_env()
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def test_a_real_call_beside_a_string_mention_still_fails(self, tmp_path: Path) -> None:
        """The shortcut must not skip a line that has both."""
        repo = _init_repo(tmp_path)
        (repo / "both.py").write_text('msg = "mentions print( ) here"\nprint("real")\n', encoding="utf-8")
        _git(repo, "add", "both.py")
        result = subprocess.run(
            ["bash", str(HOOK_PATH)], cwd=repo, capture_output=True, text=True, env=isolated_git_env()
        )
        assert result.returncode != 0, result.stdout + result.stderr


def test_allows_clean_file(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "ok.py")
    result = subprocess.run(["bash", str(HOOK_PATH)], cwd=repo, capture_output=True, text=True, env=isolated_git_env())
    assert result.returncode == 0, result.stdout + result.stderr


class TestFailsClosedOnGitFailure:
    """GH#14151: a corrupted `.git/index` used to be indistinguishable from
    "nothing staged" — reproduced with a genuinely staged violation.
    """

    def test_a_git_failure_does_not_report_clean(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path)
        (repo / "bad.py").write_text('print("hi")\n', encoding="utf-8")
        _git(repo, "add", "bad.py")
        # Corrupt the index so git errors rather than returning an empty answer.
        (repo / ".git" / "index").write_text("garbage", encoding="utf-8")

        result = subprocess.run(
            ["bash", str(HOOK_PATH)], cwd=repo, capture_output=True, text=True, env=isolated_git_env()
        )
        assert result.returncode != 0, "a git failure was indistinguishable from 'no violation'"


class TestScanCostAndRepoWideResult:
    """#14115 AC1/AC2: the two criteria the optimisation was measured against.

    AC1 asked for a whole-repo scan "in well under a minute" and AC2 for the
    violation set to come back unchanged. Neither is asserted by a crafted
    single-line test, and neither is asserted here by a stopwatch: a wall-clock
    threshold on a shared runner measures contention, not the property, and
    fails the way that teaches people to re-run CI until green (#14157 was
    exactly that defect, in a different suite).

    So the cost claim is pinned structurally instead -- at the thing that made
    it slow -- and the result claim is pinned as a count over the real tree.

    The repo-wide case took ~100s while bash read every line; one grep now picks
    the files worth reading (464 of 13493 when measured). It deliberately carries
    no pytest selection marker. ``repo_tests/hook_suites_run_in_ci_test.py`` derives which CI
    invocations must run the hook suites by splitting on each invocation's own
    ``-m`` expression, and marker-tests.yml selects a set of them; a hook test
    carrying any marker in that set makes a marker-only invocation select it,
    which breaks that guard's reasoning. It failed exactly that way when one
    was added here -- and again when this note merely spelled the marker out,
    because the guard scans the file as text. Cost is paid in the normal shard.
    """

    def test_a_batch_reports_the_real_calls_and_nothing_else(self, tmp_path: Path) -> None:
        """The grep only picks files; the line scan still decides, and a missing file is skipped."""
        repo = _init_repo(tmp_path)
        (repo / "bad.py").write_text('x = 1\nprint("hi")\n', encoding="utf-8")
        (repo / "mention.py").write_text('msg = "call print( ) if you must"\n', encoding="utf-8")
        (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "two words.py").write_text('print("hi")\n', encoding="utf-8")
        (repo / "odd_byte.py").write_bytes(b'x = "\xff\x00"\nprint("hi")\n')
        (repo / "bad.ts").write_text('console.log("hi")\n', encoding="utf-8")
        files = ["bad.py", "mention.py", "clean.py", "two words.py", "odd_byte.py", "gone.py", "bad.ts", "gone.ts"]
        result = subprocess.run(
            ["bash", str(HOOK_PATH), *files], cwd=repo, capture_output=True, text=True, env=isolated_git_env()
        )
        assert result.returncode == 1, result.stdout + result.stderr
        found = [
            line.split("VIOLATION")[1].split(" ", 1)[1] for line in result.stdout.splitlines() if "VIOLATION" in line
        ]
        assert found == ["bad.py:2", "two words.py:1", "odd_byte.py:2", "bad.ts:1"], result.stdout

    def test_a_file_the_pre_scan_cannot_read_stops_the_hook(self, tmp_path: Path) -> None:
        """grep's 2 is "not read", never "no match": the hook must not end in a clean report."""
        repo = _init_repo(tmp_path)
        (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
        real_grep = shutil.which("grep")
        fake = tmp_path / "bin" / "grep"
        fake.parent.mkdir()
        fake.write_text(f'#!/bin/bash\n[ "$1" = "-laE" ] && exit 2\nexec {real_grep} "$@"\n', encoding="utf-8")
        fake.chmod(0o755)
        env = isolated_git_env()
        env["PATH"] = f"{fake.parent}:{env['PATH']}"
        result = subprocess.run(["bash", str(HOOK_PATH), "ok.py"], cwd=repo, capture_output=True, text=True, env=env)
        assert result.returncode == 2, result.stdout + result.stderr
        assert "No print()/console.* violations found" not in result.stdout

    def test_no_subprocess_runs_before_the_raw_line_shortcut(self) -> None:
        """The property that made the scan fast, stated so it cannot regress.

        The old loop paid three subprocesses on EVERY line: an ``awk`` to strip
        strings and two ``grep``s. The fix tests the raw line with bash's own
        matcher first and bails before any of them, so the cost is now per
        *candidate*, not per line -- and candidates are a tiny fraction of a
        repository.

        A command substitution still exists in the loop (``sig=$(...)``) and
        should: stripping is genuinely needed once a line might match. What must
        not come back is a subprocess reached before the shortcut. Asserting
        "no subprocess in the loop" would be wrong and would fail today; the
        real invariant is ordering.
        """
        hook = HOOK_PATH.read_text(encoding="utf-8")
        start = hook.index("_scan_file_for_calls()")
        body = hook[start : hook.index("\n}", start)]

        shortcut = body.index('[[ "$line" =~ $match_regex ]] || continue')
        before = body[:shortcut]

        # `$((` is arithmetic expansion and spawns nothing -- the loop uses it
        # for line_num. Only a real command substitution counts, so the lookahead
        # is load-bearing rather than defensive.
        spawns = re.findall(r"\$\((?!\()|`|\| *(?:grep|awk|sed)\b", before)
        assert not spawns, (
            "a subprocess is spawned before the raw-line shortcut in "
            f"_scan_file_for_calls: {spawns}. That reinstates the per-line cost "
            "#14115 removed -- the hook took minutes over the tree and could not "
            "be used for a whole-repo scan at all."
        )

    def test_the_whole_repo_scan_completes_and_reports_a_known_set(self) -> None:
        """AC2: the repo-wide violation set, pinned.

        The crafted single-line tests prove the semantics on inputs chosen to
        exercise them. They cannot show that the shortcut drops nothing across
        real code, because a dropped detection looks exactly like a file with no
        violations. This runs the hook over every production file in the tree
        and pins the number it finds.

        Shrink-only, in the repo's ratchet idiom: fixing a violation is expected
        and must lower this number in the same commit. A *rise* is a new
        violation; a shrink this constant did not authorise is the optimisation
        silently losing a detection, which is the failure the AC exists to
        catch.
        """
        repo_root = HOOK_PATH.resolve().parents[4]
        tracked = subprocess.run(
            ["git", "ls-files", "*.py", "*.ts", "*.vue"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
            env=isolated_git_env(),
        ).stdout.split()

        result = subprocess.run(
            ["bash", str(HOOK_PATH), *tracked],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env=isolated_git_env(),
        )

        found = result.stdout.count("VIOLATION")
        assert found == _KNOWN_REPO_VIOLATIONS, (
            f"whole-repo scan reported {found} violations, expected "
            f"{_KNOWN_REPO_VIOLATIONS}. Higher: new print()/console.* landed. "
            "Lower: either they were fixed -- lower _KNOWN_REPO_VIOLATIONS in "
            "the same commit -- or the scan stopped detecting something, which "
            "is the regression this pins."
        )
