# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the hardcoded-value detector's shell-script blind spot (#14316).

``detect-hardcoded-values.sh`` used to scan only ``*.py``/``*.ts``/``*.vue``,
so no shell script was ever scanned and ``autobot-infrastructure`` was not
even in its ``SCAN_DIRS``. That is how ``User=kali``, ``chown kali:kali`` and
bare ``kali ALL=(ALL) NOPASSWD:`` sudoers lines sat in
``autobot-infrastructure/shared/scripts/utilities/fix-vnc-desktop.sh``,
``fix-vnc-wsl.sh`` and ``setup/system/setup_passwordless_sudo.sh`` while the
detector reported clean.

Every test below builds a throwaway tree under ``tmp_path`` and runs a COPY
of the real script against it -- ``REPO_ROOT`` inside the script is derived
from its own location (``dirname BASH_SOURCE/..``), so copying it to
``<tmp>/pipeline-scripts/`` makes ``<tmp>`` the resolved repo root, fully
isolated from the real checkout's own violation backlog.

Fixture strings are assembled from fragments rather than written as literal
text, so this file cannot itself be mistaken for a hardcoded credential or
fleet IP by an unrelated scanner walking test sources.
"""

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess  # nosec B404  # fixed argv, no shell
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).with_name("detect-hardcoded-values.sh")
# #14371: the entry point is thin now — the rules live in the shared library and
# the known backlog lives in the baseline, so a hermetic tree needs both. The
# real baseline is copied verbatim rather than stubbed empty: its keys name
# paths in the real checkout, so none of them match anything under tmp_path and
# the fixtures below are judged on the rules alone, while the entry point still
# exercises the same load-and-partition path CI runs.
_LIB = Path(__file__).resolve().parent.parent / "scripts" / "lib" / "hardcoded-value-rules.sh"
_BASELINE = Path(__file__).with_name("hardcoded_values_baseline.txt")


def _scan_dirs_from_lib() -> tuple:
    """Sourced, not copied or text-parsed: a parse reads where a value is
    WRITTEN, so the old parse of `SCAN_DIRS=(` returned the literal
    `${HV_SCAN_DIRS[@]}` once the list moved (#17329)."""
    cmd = ["bash", "-c", f'source "{_LIB}"; printf "%s\n" "${{HV_SCAN_DIRS[@]}}"']
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)  # nosec B603 B607
    dirs = tuple(line for line in out.stdout.splitlines() if line)
    assert "autobot-backend" in dirs, f"HV_SCAN_DIRS resolved to {dirs!r} (stderr: {out.stderr[:200]})"
    return dirs


_SCAN_DIRS = _scan_dirs_from_lib()

_BAD_ACCOUNT = "ka" + "li"
_FLEET_IP = ".".join(("172", "16", "168", "77"))


def _hermetic_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    scripts_dir = root / "pipeline-scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    target = Path(shutil.copy(_SCRIPT, scripts_dir / "detect-hardcoded-values.sh"))
    target.chmod(target.stat().st_mode | stat.S_IEXEC)
    lib_dir = root / "scripts" / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(_LIB, lib_dir / "hardcoded-value-rules.sh")
    shutil.copy(_LIB.with_name("hardcoded-value-prune.sh"), lib_dir / "hardcoded-value-prune.sh")  # #18054
    shutil.copy(_BASELINE, scripts_dir / "hardcoded_values_baseline.txt")
    # Every SCAN_DIRS entry must exist, or the script now refuses to scan a
    # partial tree (#14912 review). The fixture creates them all empty; tests
    # that care about content write into the ones they need.
    for scan_dir in _SCAN_DIRS:
        (root / scan_dir).mkdir(parents=True, exist_ok=True)
    return root


def test_a_missing_rule_library_is_fatal_not_clean(tmp_path):
    """#14371: the shared rules are a hard dependency, not a nice-to-have.

    Removing them must stop the scan, not degrade it into a run that applies no
    rules and reports a clean tree — which is what an entry point that tolerated
    a failed `source` would do, and is the failure shape every rule in the
    library exists to catch.
    """
    root = _hermetic_repo(tmp_path)
    (root / "scripts" / "lib" / "hardcoded-value-rules.sh").unlink()
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        ["bash", str(root / "pipeline-scripts" / "detect-hardcoded-values.sh"), "--json"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "refusing to report clean" in result.stderr


def test_a_missing_baseline_is_fatal_not_clean(tmp_path):
    """An unread exemption set and an empty one look identical to every caller."""
    root = _hermetic_repo(tmp_path)
    (root / "pipeline-scripts" / "hardcoded_values_baseline.txt").unlink()
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        ["bash", str(root / "pipeline-scripts" / "detect-hardcoded-values.sh"), "--json"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "baseline" in result.stderr


def _run(root: Path) -> dict:
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        ["bash", str(root / "pipeline-scripts" / "detect-hardcoded-values.sh"), "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_a_sudoers_line_in_a_shell_script_is_now_flagged(tmp_path):
    """The exact shape from #14316: a bare ``kali ALL=(ALL) NOPASSWD: ...`` line."""
    root = _hermetic_repo(tmp_path)
    infra = root / "autobot-infrastructure" / "shared" / "scripts" / "setup"
    infra.mkdir(parents=True, exist_ok=True)
    (infra / "setup_passwordless_sudo.sh").write_text(
        f"#!/bin/bash\n{_BAD_ACCOUNT} ALL=(ALL) NOPASSWD: /usr/bin/lsof\n",
        encoding="utf-8",
    )

    report = _run(root)

    assert report["other_violations"] >= 1
    # #14914 flipped this assertion, and it was the bug in one line: an account
    # identity baked into a deployment script is a hardcoded value whether or
    # not `config.vm.*` has a key for it. It used to read `== "pass"`.
    assert report["status"] == "fail", "an `other`-class violation must block the gate (#14914)"


def test_a_systemd_user_directive_in_a_shell_script_is_now_flagged(tmp_path):
    """The ``fix-vnc-desktop.sh`` shape: ``User=kali`` inside a heredoc unit file."""
    root = _hermetic_repo(tmp_path)
    infra = root / "autobot-infrastructure" / "shared" / "scripts" / "utilities"
    infra.mkdir(parents=True, exist_ok=True)
    (infra / "fix-vnc-desktop.sh").write_text(
        "#!/bin/bash\n"
        "cat > /etc/systemd/system/tigervnc.service << EOF\n"
        f"User={_BAD_ACCOUNT}\n"
        f"Group={_BAD_ACCOUNT}\n"
        "EOF\n",
        encoding="utf-8",
    )

    report = _run(root)

    assert report["other_violations"] >= 2  # one for User=, one for Group=


def test_the_fixed_variable_form_stays_clean(tmp_path):
    """The real post-#14036 fix: ``User=${VNC_USER}`` is indirection, not a
    literal, and must not become a new false positive."""
    root = _hermetic_repo(tmp_path)
    infra = root / "autobot-infrastructure" / "shared" / "scripts" / "utilities"
    infra.mkdir(parents=True, exist_ok=True)
    (infra / "fix-vnc-desktop.sh").write_text(
        "#!/bin/bash\n"
        'VNC_USER="${AUTOBOT_VNC_USER:-autobot}"\n'
        "cat > /etc/systemd/system/tigervnc.service << EOF\n"
        "User=${VNC_USER}\n"
        "Group=${VNC_USER}\n"
        "EOF\n",
        encoding="utf-8",
    )

    report = _run(root)

    assert report["total_violations"] == 0


def test_a_hardcoded_fleet_ip_in_a_shell_script_is_now_flagged(tmp_path):
    """The IP scan has the same blind spot -- shell/ansible were never included."""
    root = _hermetic_repo(tmp_path)
    shared = root / "autobot_shared"
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "deploy.sh").write_text(f"HOST={_FLEET_IP}\n", encoding="utf-8")

    report = _run(root)

    assert report["ssot_violations"] >= 1
    assert report["status"] == "fail", "a hardcoded fleet IP must still block the gate"


def test_a_hardcoded_fleet_ip_in_an_ansible_yaml_file_is_now_flagged(tmp_path):
    root = _hermetic_repo(tmp_path)
    ansible_dir = root / "autobot-slm-backend" / "ansible"
    ansible_dir.mkdir(parents=True, exist_ok=True)
    (ansible_dir / "inventory.yml").write_text(f"host: {_FLEET_IP}\n", encoding="utf-8")

    report = _run(root)

    assert report["ssot_violations"] >= 1


def test_an_unrelated_extension_is_still_ignored(tmp_path):
    """Scope check: the fix targets sh/yml/yaml, not every file in the tree."""
    root = _hermetic_repo(tmp_path)
    shared = root / "autobot_shared"
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "notes.txt").write_text(f"{_BAD_ACCOUNT} ALL=(ALL) NOPASSWD: x\n{_FLEET_IP}\n", encoding="utf-8")

    report = _run(root)

    assert report["total_violations"] == 0


def test_the_real_repository_has_no_new_blocking_violations():
    """End-to-end against the real tree, on the number that actually blocks.

    This asserted ``ssot_violations == 0`` until #14914 — which is why it was
    green on a base carrying nine unbaselined ``other`` findings. A test that
    measures a different number from the gate is not a test of the gate.

    Both halves are asserted: the count, so a regression names how many; and
    ``status``, so a change that keys the verdict off some third quantity is
    caught rather than passing on a count nobody reads any more.
    """
    result = subprocess.run(  # nosec B603 B607  # fixed argv, no shell
        ["bash", str(_SCRIPT), "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    report = json.loads(result.stdout)

    assert report["total_violations"] == 0, (
        "a hardcoded value reachable through *.sh/*.yml/*.yaml scanning must be fixed at "
        f"the source (or noqa'd if a documented example), not left to the gate: {report}"
    )
    assert report["status"] == "pass", report


# ── #14912: --prune-baseline, and the audit message that sends you to it ─────


def _write_baseline(root, lines: list[str]) -> None:
    """Replace the baseline body, keeping its header (which carries the rules)."""
    path = root / "pipeline-scripts" / "hardcoded_values_baseline.txt"
    header = [ln for ln in path.read_text(encoding="utf-8").splitlines(keepends=True) if ln.startswith("#")]
    path.write_text("".join(header) + "".join(f"{ln}\n" for ln in lines), encoding="utf-8")


def _baseline_keys(root) -> set:
    path = root / "pipeline-scripts" / "hardcoded_values_baseline.txt"
    return {ln.split("|", 1)[1] for ln in path.read_text(encoding="utf-8").splitlines() if ln[:1].isdigit()}


def _run_flag(root, flag: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603  # fixed argv, no shell
        ["bash", str(root / "pipeline-scripts" / "detect-hardcoded-values.sh"), flag],
        capture_output=True,
        text=True,
    )


def test_prune_refuses_when_the_scan_found_nothing(tmp_path):
    """An empty scan and a broken detector are indistinguishable, and this path WRITES.

    A rules file that failed to load, or scan directories that moved, would take
    every baselined entry with it — and the no-growth guard would not object,
    because shrinking is allowed by design.
    """
    root = _hermetic_repo(tmp_path)  # no scan directories exist here
    before = (root / "pipeline-scripts" / "hardcoded_values_baseline.txt").read_bytes()
    result = _run_flag(root, "--prune-baseline")
    assert result.returncode != 0
    assert "refusing to rewrite the baseline" in result.stderr
    assert (root / "pipeline-scripts" / "hardcoded_values_baseline.txt").read_bytes() == before


def test_prune_removes_a_stranded_entry_and_the_audit_then_passes(tmp_path):
    """The recovery loop the audit message now names."""
    root = _hermetic_repo(tmp_path)
    scanned = root / "autobot-backend"
    scanned.mkdir(parents=True, exist_ok=True)
    (scanned / "svc.py").write_text(f'HOST = "{_FLEET_IP}"\n', encoding="utf-8")
    _write_baseline(
        root,
        [
            f"1|ssot|autobot-backend/svc.py|{_FLEET_IP}",
            "1|ssot|autobot-backend/gone.py|" + _FLEET_IP,
        ],
    )
    assert _run_flag(root, "--audit-baseline").returncode == 1
    assert _run_flag(root, "--prune-baseline").returncode == 0
    assert _baseline_keys(root) == {f"ssot|autobot-backend/svc.py|{_FLEET_IP}"}
    assert _run_flag(root, "--audit-baseline").returncode == 0


def test_prune_cannot_add_a_key(tmp_path):
    """The property that stops prune becoming the bypass the no-growth guard prevents."""
    root = _hermetic_repo(tmp_path)
    scanned = root / "autobot-backend"
    scanned.mkdir(parents=True, exist_ok=True)
    (scanned / "known.py").write_text(f'HOST = "{_FLEET_IP}"\n', encoding="utf-8")
    # A violation that is NOT baselined — prune must leave it a violation.
    (scanned / "brand_new.py").write_text('HOST = "' + ".".join(("172", "16", "168", "91")) + '"\n', encoding="utf-8")
    _write_baseline(root, [f"1|ssot|autobot-backend/known.py|{_FLEET_IP}"])

    assert _run_flag(root, "--prune-baseline").returncode == 0
    keys = _baseline_keys(root)
    assert not any("brand_new.py" in k for k in keys), f"prune ADDED a key: {sorted(keys)}"
    assert (
        json.loads(_run_flag(root, "--json").stdout)["ssot_violations"] >= 1
    ), "prune silenced a finding it was never allowed to absorb"


def test_prune_cannot_raise_a_count(tmp_path):
    """min(baseline, found): a key baselined at 1 and found twice stays at 1."""
    root = _hermetic_repo(tmp_path)
    scanned = root / "autobot-backend"
    scanned.mkdir(parents=True, exist_ok=True)
    (scanned / "svc.py").write_text(f'A = "{_FLEET_IP}"\nB = "{_FLEET_IP}"\n', encoding="utf-8")
    _write_baseline(root, [f"1|ssot|autobot-backend/svc.py|{_FLEET_IP}"])

    assert _run_flag(root, "--prune-baseline").returncode == 0
    body = (root / "pipeline-scripts" / "hardcoded_values_baseline.txt").read_text(encoding="utf-8")
    entry = [ln for ln in body.splitlines() if ln[:1].isdigit()]
    assert entry == [f"1|ssot|autobot-backend/svc.py|{_FLEET_IP}"], entry


def test_prune_preserves_the_header(tmp_path):
    """The header carries the rules governing the file, including 'only shrinks'."""
    root = _hermetic_repo(tmp_path)
    scanned = root / "autobot-backend"
    scanned.mkdir(parents=True, exist_ok=True)
    (scanned / "svc.py").write_text(f'HOST = "{_FLEET_IP}"\n', encoding="utf-8")
    _write_baseline(root, [f"1|ssot|autobot-backend/svc.py|{_FLEET_IP}"])
    assert _run_flag(root, "--prune-baseline").returncode == 0
    text = (root / "pipeline-scripts" / "hardcoded_values_baseline.txt").read_text(encoding="utf-8")
    assert text.startswith("#")
    assert "only ever shrinks" in text.lower() or "only ever shrink" in text.lower()


def test_the_audit_failure_names_the_recovery_command(tmp_path):
    """#14912: most of this guard's cost was discoverability, not the rule."""
    root = _hermetic_repo(tmp_path)
    (root / "autobot-backend").mkdir(parents=True, exist_ok=True)
    _write_baseline(root, [f"1|ssot|autobot-backend/gone.py|{_FLEET_IP}"])
    result = _run_flag(root, "--audit-baseline")
    assert result.returncode == 1
    assert "--prune-baseline" in result.stdout, "the failure does not say how to recover"
    assert "gone.py" in result.stdout, "the failure does not name the entries"


def test_a_noop_prune_leaves_the_file_byte_identical(tmp_path):
    """#14912 review: the PR claimed this property with no committed test.

    A no-op prune is the common case — most runs find nothing stale — so a
    regression in the sort order, the collation, or the header `awk` would
    turn every such run into a whole-file diff, and nothing would have caught
    it. Asserted on bytes, not on entry counts, because that is the claim.
    """
    root = _hermetic_repo(tmp_path)
    scanned = root / "autobot-backend"
    (scanned / "svc.py").write_text(f'A = "{_FLEET_IP}"\nB = "{_FLEET_IP}"\n', encoding="utf-8")
    _write_baseline(root, [f"2|ssot|autobot-backend/svc.py|{_FLEET_IP}"])

    baseline = root / "pipeline-scripts" / "hardcoded_values_baseline.txt"
    before = baseline.read_bytes()
    result = _run_flag(root, "--prune-baseline")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 removed" in result.stdout, result.stdout
    assert baseline.read_bytes() == before, "a no-op prune rewrote the file"


def test_a_second_noop_prune_is_also_byte_identical(tmp_path):
    """Idempotence: running it twice must not drift the file either."""
    root = _hermetic_repo(tmp_path)
    (root / "autobot-backend" / "svc.py").write_text(f'A = "{_FLEET_IP}"\n', encoding="utf-8")
    _write_baseline(root, [f"1|ssot|autobot-backend/svc.py|{_FLEET_IP}"])
    baseline = root / "pipeline-scripts" / "hardcoded_values_baseline.txt"

    assert _run_flag(root, "--prune-baseline").returncode == 0
    once = baseline.read_bytes()
    assert _run_flag(root, "--prune-baseline").returncode == 0
    assert baseline.read_bytes() == once


@pytest.mark.parametrize("missing", _SCAN_DIRS)
def test_a_missing_scan_dir_refuses_instead_of_pruning(tmp_path, missing):
    """#14912 review, HIGH: a PARTIAL scan silently gutted the baseline.

    ``hv_scan_tree`` treats a missing root as a no-op, so one moved directory
    yields nothing while the others still yield plenty. The total stays
    non-zero, the empty-scan refusal never fires, and every baseline key under
    the unreached directory is dropped by ``min(kept, 0)`` — exit 0, in the
    same voice a one-entry cleanup uses.

    Parametrized over every entry so the guard cannot cover five of six.
    """
    root = _hermetic_repo(tmp_path)
    (root / "autobot-backend" / "svc.py").write_text(f'A = "{_FLEET_IP}"\n', encoding="utf-8")
    _write_baseline(
        root,
        [
            f"1|ssot|autobot-backend/svc.py|{_FLEET_IP}",
            f"1|ssot|{missing}/deep/thing.py|{_FLEET_IP}",
        ],
    )
    baseline = root / "pipeline-scripts" / "hardcoded_values_baseline.txt"
    before = baseline.read_bytes()

    shutil.rmtree(root / missing)

    result = _run_flag(root, "--prune-baseline")
    assert result.returncode != 0, result.stdout
    assert missing in result.stderr
    assert baseline.read_bytes() == before, "the baseline was rewritten from a partial scan"


@pytest.mark.parametrize("missing", _SCAN_DIRS)
def test_a_missing_scan_dir_also_refuses_to_report_or_audit(tmp_path, missing):
    """A partial scan corrupts every mode, not just prune.

    --json under-reports the counts ssot-coverage.yml decides pass/fail from,
    and --audit-baseline calls the unreached directory's entries STALE, which
    is a false accusation that sends an author to prune away real records.
    """
    root = _hermetic_repo(tmp_path)
    shutil.rmtree(root / missing)
    for flag in ("--json", "--audit-baseline"):
        result = _run_flag(root, flag)
        assert result.returncode != 0, f"{flag} reported on a partial tree: {result.stdout}"
        # #17329: `scripts` is now a scan directory AND the place the rule
        # library lives, so removing it trips the earlier "cannot load" FATAL
        # instead of the scan-directory check. Both are the same refusal --
        # an incomplete tree must not be reported on -- so the assertion is on
        # the refusal rather than on which guard got there first.
        assert (
            "does not exist" in result.stderr or "refusing to report clean" in result.stderr
        ), f"{flag} neither scanned the tree nor refused it: {result.stderr[:200]}"


def test_the_script_takes_its_scan_dirs_from_the_shared_definition(tmp_path):
    """The script must still DELEGATE its list rather than re-declare one.

    #17329: the drift that matters is "a second list exists at all" -- a
    literal is invisible to the pre-commit hook, the asymmetry this closed.
    """
    text = _SCRIPT.read_text(encoding="utf-8")
    assert 'SCAN_DIRS=("${HV_SCAN_DIRS[@]}")' in text, (
        "detect-hardcoded-values.sh no longer takes its directories from HV_SCAN_DIRS; "
        "a literal list here is invisible to the pre-commit hook (#17329)"
    )
    assert len(_SCAN_DIRS) >= 6, f"HV_SCAN_DIRS resolved implausibly small: {_SCAN_DIRS!r}"


# ── #14914: what the verdict is keyed on, and that something consumes it ─────
#
# The detector detected, counted, JSON-encoded and printed every `other`-class
# finding, and then nothing gated on any of it: `STATUS` and ssot-coverage.yml's
# job-status step were both keyed on `ssot_violations`. Eight of the twelve emit
# sites — paths, DSNs, URLs, accounts, roles, categories, timeouts, magic
# numbers — could not fail a build. Full surface, no sink.
#
# These tests cover BOTH halves, because either one alone is the same defect
# again: the producer's verdict, and the workflow step that acts on it.


def test_an_other_class_violation_alone_blocks(tmp_path):
    """The mutation, committed. A DSN literal is `other` and nothing else."""
    root = _hermetic_repo(tmp_path)
    (root / "autobot-backend" / "db.py").write_text('ENGINE = "' + "sqlite" + ':///./app.db"\n', encoding="utf-8")

    report = _run(root)

    assert report["other_violations"] >= 1, f"the fixture did not trip the rule at all: {report}"
    assert report["ssot_violations"] == 0, f"fixture must isolate the `other` class: {report}"
    assert report["total_violations"] == report["other_violations"], report
    assert report["status"] == "fail", (
        "an `other`-class violation was found, counted and reported, and the gate "
        f"still said pass — the #14914 defect: {report}"
    )


def test_a_clean_tree_still_passes(tmp_path):
    """The other direction. A gate that fails everything is not a gate."""
    root = _hermetic_repo(tmp_path)
    (root / "autobot-backend" / "db.py").write_text("ENGINE = create_engine(config.database.url)\n", encoding="utf-8")

    report = _run(root)

    assert report == {
        "status": "pass",
        "total_violations": 0,
        "ssot_violations": 0,
        "other_violations": 0,
        "warnings": 0,
        "baselined": report["baselined"],
    }, report


def test_a_warning_only_tree_stays_advisory(tmp_path):
    """WARNING is the advisory severity, and that is deliberate and unchanged.

    ``offset=0`` is the one WARNING the merged rule set emits; detector 3 chose
    it because the shape is too common to block on. Keying the gate on
    ``total_violations`` must not sweep it in — the advisory axis is severity,
    not class, and this asserts the distinction survives rather than assuming it.
    """
    root = _hermetic_repo(tmp_path)
    (root / "autobot-backend" / "query.py").write_text("offset = 0\n", encoding="utf-8")

    report = _run(root)

    assert report["warnings"] >= 1, f"the advisory fixture emitted nothing to assert on: {report}"
    assert report["total_violations"] == 0, report
    assert report["status"] == "pass", f"a WARNING blocked the gate: {report}"


_HOOK_REL = Path("autobot-infrastructure/shared/scripts/hooks/pre-commit-hardcoded-values")
_HOOK = Path(__file__).resolve().parent.parent / _HOOK_REL


def test_both_entry_points_agree_on_what_blocks(tmp_path):
    """#14914: the two entry points onto ONE rule set disagreed about the verdict.

    The pre-commit hook counts ``^VIOLATION|`` — class-agnostic, keyed on
    severity — and exits 1. The tree scan keyed its verdict on
    ``ssot_violations`` alone. So the same finding, produced by the same rule
    from the same library, blocked a commit and passed CI. The commit-time gate
    was strictly stricter than the merge-time one, which is backwards: the
    stricter check is the one a developer can skip locally.

    Driven end-to-end through BOTH real entry points on the same fixture rather
    than compared as source text, because the claim is about their verdicts.
    """
    root = _hermetic_repo(tmp_path)
    hook = root / _HOOK_REL
    hook.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(_HOOK, hook)
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
    shutil.copytree(_HOOK.parent / "lib", hook.parent / "lib")

    target = root / "autobot-backend" / "db.py"
    target.write_text('ENGINE = "' + "sqlite" + ':///./app.db"\n', encoding="utf-8")

    hook_result = subprocess.run(  # nosec B603  # fixed argv, no shell
        ["bash", str(hook), "autobot-backend/db.py"],
        capture_output=True,
        text=True,
        cwd=root,
    )
    report = _run(root)

    # Assert the fixture reached BOTH before comparing verdicts: two entry points
    # that each found nothing also "agree", and that agreement proves nothing.
    assert report["other_violations"] >= 1, f"the tree scan never saw the fixture: {report}"
    assert (
        "VIOLATION" in hook_result.stdout
    ), f"the hook never saw the fixture, so its exit code says nothing: {hook_result.stdout!r}"

    assert hook_result.returncode == 1, "the hook stopped blocking on an `other`-class violation"
    assert report["status"] == "fail", (
        "the tree scan passes a finding the commit-time hook blocks — the two entry points "
        f"onto one rule set disagree again: {report}"
    )


_WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ssot-coverage.yml"
_GATE_STEP = "Set job status"


def _gate_step_script(outputs: dict) -> list[str]:
    """The workflow's enforcement step, with its step outputs substituted in.

    Extracted and executed rather than read for the string ``total_violations``:
    a source-text assertion passes just as well over a step that computes the
    right value and then ignores it.
    """
    yaml = pytest.importorskip("yaml", reason="PyYAML needed to parse the workflow")
    doc = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["ssot-coverage"]["steps"]
    matching = [s for s in steps if s.get("name") == _GATE_STEP]
    # Assert the target EXISTS before asserting anything about it: a renamed or
    # deleted step would otherwise make every case below vacuously pass.
    assert len(matching) == 1, (
        f"expected exactly one '{_GATE_STEP}' step in {_WORKFLOW.name}; found {len(matching)}. "
        "If it was renamed, rename it here — do not let this test go quiet."
    )
    script = matching[0]["run"]

    expr = re.compile(r"\$\{\{\s*steps\.ssot_check\.outputs\.(\w+)\s*\}\}")
    referenced = set(expr.findall(script))
    assert "status" in referenced, (
        f"the gate step no longer reads the detector's verdict; it reads {sorted(referenced)}. "
        "#14914: the verdict is computed once, in detect-hardcoded-values.sh."
    )
    unknown = referenced - set(outputs)
    assert not unknown, f"the gate step reads outputs this test does not supply: {sorted(unknown)}"

    return ["bash", "-eo", "pipefail", "-c", expr.sub(lambda m: outputs[m.group(1)], script)]


_PASSING_OUTPUTS = {
    "status": "pass",
    "exit_code": "0",
    "total_violations": "0",
    "ssot_violations": "0",
    "other_violations": "0",
}


@pytest.mark.parametrize(
    ("overrides", "expect_failure", "why"),
    [
        ({}, False, "a clean run must not be failed by the gate step"),
        (
            {"status": "fail", "total_violations": "9", "other_violations": "9"},
            True,
            "nine `other`-class findings and status=fail must fail the job — this is the "
            "exact shape that sat green on the merged base",
        ),
        (
            {"status": "fail", "total_violations": "1", "ssot_violations": "1"},
            True,
            "an ssot finding must still block, as it has since #2874",
        ),
        (
            {"status": "unknown", "total_violations": "0"},
            True,
            "an unparseable detector result is not a clean result",
        ),
        (
            {"exit_code": "1"},
            True,
            "a detector that did not complete reports no verdict; a FATAL scan-dir "
            "refusal used to be swallowed and read as pass",
        ),
    ],
)
def test_the_workflow_step_enforces_the_detectors_verdict(overrides, expect_failure, why):
    outputs = dict(_PASSING_OUTPUTS, **overrides)
    result = subprocess.run(  # nosec B603  # fixed argv, no shell injection
        _gate_step_script(outputs), capture_output=True, text=True
    )
    failed = result.returncode != 0
    assert failed is expect_failure, f"{why} (exit={result.returncode}, out={result.stdout!r})"
