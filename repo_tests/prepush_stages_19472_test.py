#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""pre-push stages run in parallel, a pass is cached by content, and every push runs the fast gate (#19472).

The stage helpers are the hook's OWN functions, extracted verbatim and driven in a throwaway
repo; the fast gate is driven through the whole hook. A reimplementation here would agree with
itself and prove nothing.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from repo_tests._machine_slot_hook import fake_load
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, isolated_git_env, make_repo

_HOOK = repo_root() / "tools" / "git-hooks" / "pre-push"
_SOURCE = _HOOK.read_text(encoding="utf-8")
_STAGE_FNS = (
    "did_not_run",
    "could_not_run",
    "stage_cache_dir",
    "stage_key",
    "stage_marker",
    "stage_cached",
    "stage_begin",
    "stage_exit",
    "stage_budget",
    "stage_track",
    "machine_slot_clock",
    "stage_wait_one",
    "stage_wait_all",
    "stage_record",
    "stage_cache_usable",
)
_STUBS = (
    "RED=; CLR=; EXIT_CODE=0; ALLOW_UNRUNNABLE=0; ALLOW_TIMEOUT=0; STRICT_TIMEOUT=0; STAGE_CLEAN=1\n"
    "STAGE_PIDS=(); STAGE_LOGS=(); STAGE_NAMES=(); STAGE_KEYS=(); STAGE_STARTS=(); MAX_BUDGET=60\n"
    'log() { echo "LOG $*" >&2; }\n'
    "machine_slot_wait() { :; }\n"
    'ok() { echo "OK $*" >&2; }; fail() { echo "FAIL $*" >&2; }; warn() { echo "WARN $*" >&2; }\n'
)


def _fn(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n(?:.*\n)*?\}}$", _SOURCE, re.MULTILINE)
    assert match, f"the hook no longer defines {name} — move this test with it, do not delete it"
    return match.group(0)


def _stage(name: str, body: str) -> str:
    """One stage, shaped exactly as the hook launches one."""
    return (
        f'key=$(stage_key "{name}" src)\n'
        f'if ! stage_cached "{name}" "$key"; then\n'
        f'stage_begin "{name}" "$key"\n'
        f'( EXIT_CODE=0; STAGE_CLEAN=1\n{body}\nstage_exit ) </dev/null >"$STAGE_LOG" 2>&1 &\n'
        "stage_track $!\nfi\n"
    )


def _run(repo: Path, *stages: str, sha: str = "", **env: str) -> subprocess.CompletedProcess[str]:
    """The stages against `sha` (default HEAD), the cache decided as the hook decides it."""
    head = sha or git(repo, "rev-parse", "HEAD").stdout.strip()
    script = "\n".join(
        [
            _STUBS,
            f"local_sha={head}",
            *(_fn(n) for n in _STAGE_FNS),
            "STAGE_CACHE_OK=0; stage_cache_usable && STAGE_CACHE_OK=1",
            *stages,
            "stage_wait_all",
            'echo "exit=$EXIT_CODE"',
        ]
    )
    # The knobs default ON here: a caller's AUTOBOT_PREPUSH_CACHE=0 (a hook run in its env) must not leak in.
    knobs = {"AUTOBOT_PREPUSH_CACHE": "1", "AUTOBOT_PREPUSH_PARALLEL": "1"}
    full_env = {**isolated_git_env(), **knobs, **env}
    return subprocess.run(["bash", "-c", script], cwd=repo, capture_output=True, text=True, check=False, env=full_env)


def _repo(tmp_path: Path, content: str = "one") -> Path:
    repo = make_repo(tmp_path / "repo")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "a.txt").write_text(content, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", content)
    return repo


_PASS = _stage("A", 'echo A1 >&2; sleep 0.3; echo A2 >&2; ok "A"')
_FAIL = _stage("B", 'echo B1 >&2; sleep 0.1; echo B2 >&2; fail "B"; EXIT_CODE=1')
_UNRUNNABLE = _stage("C", 'ALLOW_UNRUNNABLE=1; could_not_run "C" "no install"')


class TestParallelStages:
    def test_one_failing_stage_blocks_the_push(self, tmp_path: Path) -> None:
        done = _run(_repo(tmp_path), _PASS, _FAIL)
        assert "exit=1" in done.stdout

    def test_all_passing_stages_pass(self, tmp_path: Path) -> None:
        done = _run(_repo(tmp_path), _PASS, _stage("D", 'ok "D"'))
        assert "exit=0" in done.stdout

    def test_each_stage_prints_as_one_block(self, tmp_path: Path) -> None:
        lines = _run(_repo(tmp_path), _PASS, _FAIL).stderr.splitlines()
        assert lines[lines.index("A1") + 1] == "A2"
        assert lines[lines.index("B1") + 1] == "B2"

    def test_a_slow_stage_prints_a_heartbeat_naming_it_and_its_budget(self, tmp_path: Path) -> None:
        """#17641: a stage that outlives AUTOBOT_PREPUSH_HEARTBEAT is announced, not silent."""
        slow = _stage("S", 'stage_budget 77; sleep 3; ok "S"')
        done = _run(_repo(tmp_path), slow, AUTOBOT_PREPUSH_HEARTBEAT="1")
        assert "exit=0" in done.stdout, done.stderr
        assert "LOG S: still running after" in done.stderr and "stage budget 77s" in done.stderr, done.stderr

    def test_a_stage_failure_survives_an_earlier_parent_failure_reset(self, tmp_path: Path) -> None:
        # The subshell resets EXIT_CODE; the parent's own earlier failure must still stand.
        done = _run(_repo(tmp_path), "EXIT_CODE=1", _PASS)
        assert "exit=1" in done.stdout

    def test_serial_mode_reaches_the_same_verdict(self, tmp_path: Path) -> None:
        done = _run(_repo(tmp_path), _PASS, _FAIL, AUTOBOT_PREPUSH_PARALLEL="0")
        assert "exit=1" in done.stdout

    def test_an_allowed_could_not_run_does_not_block(self, tmp_path: Path) -> None:
        assert "exit=0" in _run(_repo(tmp_path), _UNRUNNABLE).stdout


def _markers(repo: Path) -> list[Path]:
    return sorted((repo / ".git" / "autobot-prepush-cache").glob("*"))


class TestContentKeyedPassCache:
    def test_a_pass_is_recorded_under_the_git_dir_and_a_hit_skips(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        assert "OK A" in _run(repo, _PASS).stderr
        assert len(_markers(repo)) == 1
        assert git(repo, "status", "--porcelain").stdout == "", "the cache must never land in the tree"
        again = _run(repo, _PASS)
        assert "A1" not in again.stderr
        assert re.search(r"OK A: unchanged since a recorded pass @ [0-9a-f]{10}, skipped", again.stderr)

    def test_a_changed_input_runs_again(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _run(repo, _PASS)
        (repo / "src" / "a.txt").write_text("two", encoding="utf-8")
        git(repo, "commit", "-qam", "two")
        assert "A1" in _run(repo, _PASS).stderr

    def test_a_fail_is_never_cached(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _run(repo, _FAIL)
        assert _markers(repo) == []
        assert "B1" in _run(repo, _FAIL).stderr

    def test_an_allowed_could_not_run_is_never_cached(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _run(repo, _UNRUNNABLE)
        assert _markers(repo) == []

    def test_a_dirty_tree_neither_writes_nor_uses_the_cache(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        (repo / "src" / "scratch.txt").write_text("untracked", encoding="utf-8")
        _run(repo, _PASS)
        assert _markers(repo) == [], "a pass on a dirty tree describes no commit"
        (repo / "src" / "scratch.txt").unlink()
        _run(repo, _PASS)
        assert len(_markers(repo)) == 1
        (repo / "src" / "a.txt").write_text("edited", encoding="utf-8")
        assert "A1" in _run(repo, _PASS).stderr, "a recorded pass must not answer for a modified tree"

    def test_a_head_other_than_the_pushed_sha_does_not_use_the_cache(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _run(repo, _PASS)
        pushed = git(repo, "rev-parse", "HEAD").stdout.strip()
        (repo / "src" / "b.txt").write_text("b", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "later")
        assert "A1" in _run(repo, _PASS, sha=pushed).stderr

    def test_a_docs_change_invalidates_the_pytest_key(self, tmp_path: Path) -> None:
        assert 'pytest_key=$(stage_key "pytest|${PYTEST_PYTHON}|${selection}" "")' in _SOURCE
        repo = _repo(tmp_path)
        key = 'stage_key "pytest|py|sel" ""'
        first = _run(repo, f'echo "key=$({key})"').stdout
        (repo / "docs").mkdir()
        (repo / "docs" / "x.md").write_text("doc", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "docs")
        assert first != _run(repo, f'echo "key=$({key})"').stdout

    def test_a_frontend_key_follows_the_install_and_is_empty_without_one(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        lock = repo / "app" / "node_modules" / ".package-lock.json"
        probe = (
            f"{_fn('fe_key')}\nproject_dir={repo}/app\n"
            'fe_install=$(sha256sum "$project_dir/node_modules/.package-lock.json" 2>/dev/null | cut -c1-64)\n'
            'fe_env="install=${fe_install}"; key=$(fe_key vitest sel); echo "key=[$key]"\n'
            'stage_cached vitest "$key" || echo MISS'
        )
        assert "key=[]" in _run(repo, probe).stdout and "MISS" in _run(repo, probe).stdout
        lock.parent.mkdir(parents=True)
        lock.write_text('{"v": 1}', encoding="utf-8")
        first = _run(repo, probe).stdout
        lock.write_text('{"v": 2}', encoding="utf-8")
        assert "key=[]" not in first and first != _run(repo, probe).stdout

    def test_a_change_in_any_tree_changes_the_frontend_key(self, tmp_path: Path) -> None:
        assert "fe_reach_trees" not in _SOURCE, "the config parse failed open; the whole tree is the key"
        repo = _repo(tmp_path)
        probe = f"{_fn('fe_key')}\nfe_install=x; fe_env=e\n" 'echo "key=$(fe_key vitest sel)"'
        before = _run(repo, probe).stdout
        for tree in ("unrelated", "docs", "app"):
            (repo / tree).mkdir(exist_ok=True)
            (repo / tree / "z.ts").write_text(tree, encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", tree)
            after = _run(repo, probe).stdout
            assert after != before, tree
            before = after

    def test_the_cache_can_be_switched_off(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _run(repo, _PASS)
        assert "A1" in _run(repo, _PASS, AUTOBOT_PREPUSH_CACHE="0").stderr

    def test_every_heavy_run_is_a_stage(self) -> None:
        for name in ("vue-tsc ${project}", "vitest ${project}", "vitest related ${project}", "pytest", "fast guards"):
            assert f'stage_begin "{name}"' in _SOURCE, name
        assert _SOURCE.count("stage_exit\n") >= 4
        assert "  stage_wait_all\ndone\n" in _SOURCE, "every ref's stages are collected before the next ref"


_GUARD_LIST_REL = "tools/git-hooks/fast_guard_tests.txt"
_GUARD_LIST = repo_root() / _GUARD_LIST_REL


def _guard_list() -> list[str]:
    """The tracked list, parsed as the hook parses it: `#` comments and blank lines dropped."""
    lines = (line.split("#", 1)[0].strip() for line in _GUARD_LIST.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line]


def _shim(tmp_path: Path) -> str:
    """`python3` -> this interpreter (it has pytest); `gh` -> a no-PR answer, never the network."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shims = {
        "python3": f'#!/bin/sh\nexec "{sys.executable}" "$@"\n',
        "gh": "#!/bin/sh\necho 'no pull requests found for branch' >&2\nexit 1\n",
    }
    for name, text in shims.items():
        (bin_dir / name).write_text(text, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    return f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"


def _gate_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """main with the guard files (trivially passing) and a stub repin, then one branch commit."""
    repo = make_repo(tmp_path / "repo")
    for guard in _guard_list():
        (repo / guard).parent.mkdir(parents=True, exist_ok=True)
        (repo / guard).write_text("def test_ok():\n    pass\n", encoding="utf-8")
    (repo / _GUARD_LIST_REL).parent.mkdir(parents=True, exist_ok=True)
    (repo / _GUARD_LIST_REL).write_text(_GUARD_LIST.read_text(encoding="utf-8"), encoding="utf-8")
    (repo / "scripts" / "repin_reach_floors.py").write_text("print('OK nothing stale')\n", encoding="utf-8")
    # The hardcoded-values audit runs on every push; this fixture's detector finds nothing.
    detector = repo / "pipeline-scripts" / "detect-hardcoded-values.sh"
    detector.parent.mkdir()
    detector.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    detector.chmod(0o755)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    (repo / "mod.py").write_text("X = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "change")
    return repo, base, git(repo, "rev-parse", "HEAD").stdout.strip()


def _push(tmp_path: Path, branch: str, **env: str) -> subprocess.CompletedProcess[str]:
    repo, base, head = _gate_repo(tmp_path)
    # #21906: the hook queues for a machine-wide slot while the real load average is at or above its ceiling, so
    # under `-n auto` it waited out the 300 s timeout below. Own slot dir and a fixed load: no host state is read.
    slots = tmp_path / "slots"
    full_env = {**isolated_git_env(), "PATH": _shim(tmp_path), "AUTOBOT_PREPUSH_CACHE": "0", **env}
    full_env.pop("AUTOBOT_MACHINE_SLOT_HELD", None)
    full_env.pop("CI", None)
    full_env.update(
        AUTOBOT_MACHINE_SLOT_DIR=str(slots), AUTOBOT_MACHINE_SLOT_LOADAVG=str(fake_load(tmp_path / "loadavg"))
    )
    return subprocess.run(
        ["bash", str(_HOOK)],
        input=f"refs/heads/{branch} {head} refs/heads/{branch} {base}\n",
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=full_env,
        timeout=300,
    )


def _guards(
    tmp_path: Path,
    *,
    guard: str = "pass",
    python: str = sys.executable,
    pushed_list: str | None = None,
    tree_list: bool = True,
) -> subprocess.CompletedProcess[str]:
    """The hook's own run_fast_guards (the guard-test leg, opt-in since #21329).

    *pushed_list* replaces the list in a further commit, which becomes the pushed `local_sha`;
    an empty string removes the file from that commit, and *tree_list* then decides whether an
    untracked working-tree copy remains for the hook to fall back to.
    """
    repo, _, head = _gate_repo(tmp_path)
    if pushed_list is not None:
        target = repo / _GUARD_LIST_REL
        if pushed_list == "":
            target.unlink()
        else:
            target.write_text(pushed_list, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "list")
        head = git(repo, "rev-parse", "HEAD").stdout.strip()
        if pushed_list == "" and tree_list:
            target.write_text(_GUARD_LIST.read_text(encoding="utf-8"), encoding="utf-8")
    (repo / _guard_list()[0]).write_text(f"def test_x():\n    {guard}\n", encoding="utf-8")
    script = "\n".join(
        [
            _STUBS,
            f"REPO_ROOT={repo}; PYTEST_PYTHON={python}; MAX_BUDGET=60; local_sha={head}",
            f"FAST_GUARD_LIST={_GUARD_LIST_REL}",
            "pytest_xdist_args() { :; }; failure_excerpt() { printf '%s\\n' \"$1\" | tail -5; }",
            _fn("did_not_run"),
            _fn("could_not_run"),
            _fn("machine_slot_clock"),
            _fn("stage_budget"),
            _fn("fast_guard_tests"),
            _fn("remote_guard_pytest"),
            _fn("run_fast_guards"),
            "run_fast_guards",
            'echo "exit=$EXIT_CODE clean=$STAGE_CLEAN"',
        ]
    )
    return subprocess.run(
        ["bash", "-c", script], cwd=repo, capture_output=True, text=True, check=False, env=isolated_git_env()
    )


def _floors(
    tmp_path: Path,
    *,
    repin: str = "print('OK')",
    source: str = "declare(x)\n",
    name: str = "g_guard.py",
    decoy: str = "",
    changed_only: str = "",
    budget_arg: str = "",
    strict: bool = False,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """The hook's own run_reach_floor_check over a push that adds one .py file holding *source*.

    The stub script is `repin`; `timeout` answers 124 for one that says TimeoutError and records the budget it was
    given in budget.txt. *decoy* is a second file that declares a floor and is in the commit but not in the
    changed list *changed_only* (when set); *budget_arg* is the third argument of the check. Returns the run and
    the argv the stub received ("" when it never ran).
    """
    repo, base, _ = _gate_repo(tmp_path)
    (repo / name).write_text(source, encoding="utf-8")
    if decoy:
        (repo / decoy).write_text("declare(y)\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "guard")
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    changed = changed_only or git(repo, "diff", "--name-only", f"{base}..{head}").stdout
    stub = "import sys; open('argv.txt', 'w').write(' '.join(sys.argv[1:]))\n" + repin + "\n"
    (repo / "scripts" / "repin_reach_floors.py").write_text(stub, encoding="utf-8")
    script = "\n".join(
        [
            _STUBS,
            "STRICT_TIMEOUT=1" if strict else "STRICT_TIMEOUT=0",  # AUTOBOT_PREPUSH_STRICT_TIMEOUT (#21329)
            f"REPO_ROOT={repo}; PYTEST_PYTHON={sys.executable}; MAX_BUDGET=60; local_sha={head}",
            'timeout() { echo "$3" > budget.txt; shift 3; if grep -q TimeoutError scripts/repin_reach_floors.py; then return 124; fi; "$@"; }',
            _fn("did_not_run"),
            _fn("could_not_run"),
            _fn("stage_budget"),
            _fn("reach_floor_inputs_changed"),
            _fn("run_reach_floor_check"),
            f'run_reach_floor_check {base} "{changed}" {budget_arg}',
            'echo "exit=$EXIT_CODE clean=$STAGE_CLEAN"',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script], cwd=repo, capture_output=True, text=True, check=False, env=isolated_git_env()
    )
    argv = repo / "argv.txt"
    return done, (argv.read_text(encoding="utf-8") if argv.exists() else "")


#: Guards added 2026-10-25: each caught a real failure that day.
_ADDED = (
    "repo_tests/symbol_fork_ratchet_17312_test.py",
    "repo_tests/frontend_api_contract_ratchet_test.py",
    "repo_tests/migration_gate_filter_covers_what_its_tests_import_test.py",
)

#: Required fast-guard membership, pinned HERE so dropping a guard from the list file fails
#: this test instead of silently shrinking the gate (#21082).
_REQUIRED_GUARDS = ("repo_tests/lint/canonical/rules/test_py_celery_private_event_loop.py",)


class TestFastGate:
    def test_required_guards_are_in_the_fast_gate_independent_of_the_list_file(self) -> None:
        assert set(_REQUIRED_GUARDS) <= set(_guard_list())
        assert [g for g in _REQUIRED_GUARDS if not (repo_root() / g).is_file()] == []

    def test_the_guard_set_is_distinct_existing_guards_including_todays(self) -> None:
        guards = _guard_list()
        assert len(guards) == len(set(guards)) and len(guards) >= len(_ADDED)
        assert set(_ADDED) <= set(guards)
        assert [g for g in guards if not (repo_root() / g).is_file()] == []
        assert "scripts/repin_reach_floors.py --check" in _SOURCE
        assert "train_mode_ref" not in _SOURCE and "train_range_ok" not in _SOURCE

    def test_every_branch_runs_only_the_fast_gate(self, tmp_path: Path) -> None:
        for branch in ("issue-x", "train-x"):
            done = _push(tmp_path / branch, branch)
            assert "fast gate: reach-floor pins for changed guards only" in done.stderr, done.stderr[-3000:]
            # #21329: the guard pytest is CI's short-check; the fixture changes no floor-declaring file.
            assert "fast guards" not in done.stderr and "guard file(s) pass" not in done.stderr, done.stderr[-3000:]
            assert "reach floors: skipped" in done.stderr, done.stderr[-3000:]
            assert "pytest selection" not in done.stderr and "pytest selected" not in done.stderr
            assert done.returncode == 0, done.stderr[-3000:]

    def test_the_guard_leg_is_opt_in_and_the_default_path_never_runs_it(self, tmp_path: Path) -> None:
        """#21329: CI's short-check runs fast_guard_tests.txt on every PR, so the default push does not."""
        assert '[ "$guards_here" != "1" ] || run_fast_guards' in _SOURCE
        assert _SOURCE.count("run_fast_guards\n") == 1, "the guard leg has a second, unconditional caller"
        opted_in = _push(tmp_path, "issue-x", AUTOBOT_PREPUSH_GUARDS="1")
        tail = opted_in.stderr[-3000:]
        assert f"fast guards locally: {len(_guard_list())} guard file(s) pass" in tail, tail
        assert opted_in.returncode == 0, tail

    def test_the_opt_in_runs_the_full_local_suites(self, tmp_path: Path) -> None:
        done = _push(tmp_path, "issue-x", AUTOBOT_PREPUSH_FULL="1")
        assert "AUTOBOT_PREPUSH_FULL=1: running the full local" in done.stderr
        assert "fast guards" not in done.stderr
        # The fixture carries no tools/lint, so Phase 0c's selection reports itself; it RAN.
        assert "pytest selection" in done.stderr or "pytest selected" in done.stderr, done.stderr[-3000:]

    def test_the_frontend_suites_are_skipped_unless_opted_in(self) -> None:
        gate = '  [ "$PREPUSH_FULL" = "1" ] || frontend_changed=""\n'
        assert _SOURCE.count(gate) == 1
        assert (
            _SOURCE.find("frontend_changed=$(echo")
            < _SOURCE.find(gate)
            < _SOURCE.find("for project in $FRONTEND_PROJECTS")
        )

    def test_an_interpreter_without_pytest_is_could_not_run_not_a_pass(self, tmp_path: Path) -> None:
        shim = tmp_path / "nopytest"
        shim.write_text(
            f'#!/bin/sh\ncase "$*" in *"import pytest"*|*"-m pytest"*) exit 1;; esac\nexec "{sys.executable}" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        done = _guards(tmp_path, python=str(shim))
        assert "exit=1 clean=0" in done.stdout and "cannot import pytest" in done.stderr

    def test_the_list_is_a_tracked_file_the_hook_reads_from_the_pushed_commit(self) -> None:
        assert f'FAST_GUARD_LIST="{_GUARD_LIST_REL}"' in _SOURCE
        assert 'git show "${local_sha}:${FAST_GUARD_LIST}"' in _fn("fast_guard_tests")
        assert "cat <<'EOF'" not in _fn("fast_guard_tests"), "the list is baked into the hook again"

    def test_the_pushed_commits_list_governs_not_the_working_tree(self, tmp_path: Path) -> None:
        # The pushed commit drops every guard but the first; the working tree still names every listed guard.
        done = _guards(tmp_path, pushed_list="# one only\n" + _guard_list()[0] + "\n")
        assert "exit=0" in done.stdout and "fast guards locally: 1 guard file(s) pass" in done.stderr, done.stderr

    def test_a_listed_guard_absent_from_the_pushed_commit_blocks(self, tmp_path: Path) -> None:
        listed = _GUARD_LIST.read_text(encoding="utf-8") + "repo_tests/gone_from_this_commit_test.py\n"
        done = _guards(tmp_path, pushed_list=listed)
        assert "exit=1" in done.stdout and "gone_from_this_commit_test.py" in done.stderr, done.stderr

    def test_a_commit_without_the_list_falls_back_to_the_working_tree(self, tmp_path: Path) -> None:
        done = _guards(tmp_path, pushed_list="")
        assert (
            "exit=0" in done.stdout and f"fast guards locally: {len(_guard_list())} guard file(s) pass" in done.stderr
        ), done.stderr

    def test_no_list_anywhere_blocks_rather_than_running_nothing(self, tmp_path: Path) -> None:
        done = _guards(tmp_path, pushed_list="", tree_list=False)
        assert "exit=1" in done.stdout and "no fast guard list" in done.stderr, done.stderr

    def test_a_failing_fast_guard_blocks(self, tmp_path: Path) -> None:
        done = _guards(tmp_path, guard="assert False")
        assert "exit=1" in done.stdout and "FAIL fast guards failed" in done.stderr

    def test_a_repin_crash_blocks(self, tmp_path: Path) -> None:
        done, _ = _floors(tmp_path, repin="raise SystemExit(1)")
        assert "exit=1" in done.stdout and "crashed (exit 1)" in done.stderr

    def test_a_repin_exit_2_passes_but_is_never_cached_and_names_the_unmeasured(self, tmp_path: Path) -> None:
        repin = "import sys; print('ERROR: 1 guard module(s) failed to import: g', file=sys.stderr); sys.exit(2)"
        done, _ = _floors(tmp_path, repin=repin)
        # The push passes (exit 0) but the stage is unclean, so stage_exit returns 3: never cached.
        assert "exit=0 clean=0" in done.stdout, done.stderr
        assert (
            "WARN reach floors NOT measured for some guards: ERROR: 1 guard module(s) failed to import: g"
            in done.stderr
        )

    def test_a_repin_exit_1_with_stale_lines_is_stale_not_a_crash(self, tmp_path: Path) -> None:
        done, _ = _floors(tmp_path, repin="print('STALE x'); raise SystemExit(1)")
        assert "reach floors are stale" in done.stderr and "crashed" not in done.stderr

    def test_a_floor_stale_only_on_the_base_warns_and_does_not_block(self, tmp_path: Path) -> None:
        done, _ = _floors(tmp_path, repin="print('BASE-STALE x: grew on main')")
        assert "exit=0" in done.stdout, done.stderr
        assert "reach floors stale on main, not blocking this push: 1" in done.stderr

    def test_a_repin_stale_line_blocks(self, tmp_path: Path) -> None:
        done, _ = _floors(tmp_path, repin="print('STALE x')")
        assert "exit=1" in done.stdout and "reach floors are stale" in done.stderr

    def test_a_repin_timeout_warns_and_does_not_block_by_default(self, tmp_path: Path) -> None:
        done, _ = _floors(tmp_path, repin="raise TimeoutError")  # #21329: CI enforces the pins; never cached
        assert "exit=0 clean=0" in done.stdout and "CI is the gate" in done.stderr, done.stderr
        strict, _ = _floors(tmp_path / "s", repin="raise TimeoutError", strict=True)
        assert "exit=1 clean=0" in strict.stdout and "DID NOT RUN" in strict.stderr

    def test_the_floor_check_is_scoped_to_the_pushed_range_and_changed_guards(self, tmp_path: Path) -> None:
        """#21329: the base and the pushed sha reach the script, which then measures only the changed guards."""
        done, argv = _floors(tmp_path)
        assert "exit=0" in done.stdout, done.stderr
        assert re.fullmatch(r"--check --changed-since [0-9a-f]{40} --head [0-9a-f]{40} --changed-only", argv), argv

    def test_a_path_with_glob_characters_is_matched_literally(self, tmp_path: Path) -> None:
        """A changed `g[1].py` must not match the unchanged, floor-declaring `g1.py` as a glob pathspec would."""
        done, argv = _floors(
            tmp_path,
            repin="print('STALE x')",
            source="X = 1\n",
            name="g[1].py",
            decoy="g1.py",
            changed_only="g[1].py\n",
        )
        assert argv == "", "the check ran: g[1].py was read as a glob and matched g1.py"
        assert "exit=0" in done.stdout and "reach floors: skipped" in done.stderr, done.stderr

    def test_a_literal_path_that_declares_a_floor_still_runs_the_check(self, tmp_path: Path) -> None:
        done, argv = _floors(tmp_path, name="g[1].py")
        assert argv.startswith("--check"), done.stderr

    def test_the_floor_check_gets_the_full_budget_by_default(self, tmp_path: Path) -> None:
        done, _ = _floors(tmp_path)
        assert (tmp_path / "repo" / "budget.txt").read_text(encoding="utf-8").strip() == "60", done.stderr

    def test_the_opt_in_path_gives_the_floor_check_the_remaining_budget(self, tmp_path: Path) -> None:
        """#17641: the guard leg and the floor leg share one MAX_BUDGET; the caller passes what is left."""
        done, _ = _floors(tmp_path, budget_arg="75")
        assert (tmp_path / "repo" / "budget.txt").read_text(encoding="utf-8").strip() == "75", done.stderr

    def test_the_remaining_budget_is_max_less_elapsed_with_a_floor_of_60s(self, tmp_path: Path) -> None:
        def left(max_budget: int, start: int, now: int) -> str:
            uptime = tmp_path / f"uptime_{max_budget}_{start}_{now}"
            uptime.write_text(f"{now}.50 1.00\n", encoding="utf-8")
            script = "\n".join(
                [
                    _fn("machine_slot_clock"),
                    _fn("reach_floor_budget"),
                    f"MAX_BUDGET={max_budget}",
                    f"reach_floor_budget {start}",
                ]
            )
            env = {**isolated_git_env(), "AUTOBOT_MACHINE_SLOT_UPTIME": str(uptime)}
            return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, env=env).stdout

        assert left(600, 1000, 1000) == "600"  # default path: nothing used
        assert left(600, 1000, 1200) == "400"  # guard leg took 200 s
        assert left(600, 1000, 1590) == "60"  # a slow first leg cannot starve the pins below the floor

    def test_a_push_changing_no_floor_declaring_file_skips_the_floor_check(self, tmp_path: Path) -> None:
        done, argv = _floors(tmp_path, repin="print('STALE x')", source="X = 1\n")
        assert argv == "", "the check ran although no changed .py declares a floor"
        assert "exit=0" in done.stdout and "reach floors: skipped" in done.stderr, done.stderr
