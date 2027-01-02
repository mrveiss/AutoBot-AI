#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A blocked push shows the failing test, not the last 25 lines (#17961).

vitest prints its failures BEFORE its summary, and the hook appends the
dependency-floor report after it, so `tail -25` of a real failure showed only
"Start at", "Duration" and the floor list. That hid the #18495 failure through
five blocked pushes. These tests run the hook's own `failure_excerpt` on
recorded output shapes, rather than a copy of it.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from repo_tests._paths import repo_root

_HOOK = repo_root() / "tools" / "git-hooks" / "pre-push"
_FUNC = re.compile(r"^failure_excerpt\(\) \{\n(?:.*\n)*?\}$", re.MULTILINE)

#: The 22-line floor report the hook prints after vitest's summary.
_FLOOR = "".join(f"[dependency-floor]   pkg{i}: installed 1.0.0, declared ^2.0.0\n" for i in range(22))

#: Shape of the run that blocked #18495 (load-a, 2026-10-16), ANSI colour kept.
_VITEST_FAILURE = (
    " \x1b[31mFAIL\x1b[39m  src/components/schedule/__tests__/SchedulePickerField.i18n.test.ts"
    " > SchedulePickerField i18n (#18432) > en: every summary renders as prose\n"
    "Error: Test timed out in 10000ms.\n"
    " ❯ src/components/schedule/__tests__/SchedulePickerField.i18n.test.ts:50:32\n"
    + "     48|   })\n" * 30
    + " Test Files  5 failed | 257 passed (262)\n"
    "      Tests  15 failed | 2756 passed (2771)\n"
    "   Start at  08:20:06\n"
    "   Duration  376.71s (transform 647.88s, environment 3516.82s)\n" + _FLOOR
)

#: Every test passed, but an unhandled error makes vitest exit 1.
_UNHANDLED = (
    " ✓ src/a.test.ts (3 tests) 12ms\n"
    "⎯⎯⎯⎯⎯⎯ Unhandled Errors ⎯⎯⎯⎯⎯⎯\n"
    "Vitest caught 1 unhandled error during the test run.\n"
    "⎯⎯⎯⎯ Unhandled Rejection ⎯⎯⎯⎯\n"
    "TypeError: Cannot read properties of undefined (reading 'x')\n"
    " ❯ src/components/workflow/WorkflowCanvas.vue:120:5\n"
    'This error originated in "src/components/workflow/__tests__/WorkflowCanvas.search.test.ts" test file.\n'
    " Test Files  262 passed (262)\n"
    "      Tests  2881 passed (2881)\n"
    "     Errors  1 error\n" + _FLOOR
)

_PYTEST_FAILURE = (
    "...F..\n"
    "FAILED repo_tests/x_test.py::test_y - AssertionError: expected 1 got 2\n"
    "========== 1 failed, 5 passed in 2.1s ==========\n" + _FLOOR
)


def _excerpt(output: str) -> str:
    match = _FUNC.search(_HOOK.read_text(encoding="utf-8"))
    assert match, "the hook no longer defines failure_excerpt -- move this test with it, do not delete it"
    script = f'{match.group(0)}\nfailure_excerpt "$(cat)"'
    done = subprocess.run(["bash", "-c", script], input=output, capture_output=True, text=True, check=True)
    return done.stdout


def test_the_failing_test_name_and_its_error_reach_the_output() -> None:
    out = _excerpt(_VITEST_FAILURE)
    assert "SchedulePickerField.i18n.test.ts > SchedulePickerField i18n (#18432) > en:" in out
    assert "Test timed out in 10000ms" in out
    assert "5 failed | 257 passed" in out


def test_the_old_tail_would_have_hidden_it() -> None:
    """Contrast: the shape really does defeat a fixed tail, so the test above is not vacuous."""
    tail = "\n".join(_VITEST_FAILURE.splitlines()[-25:])
    assert "SchedulePickerField" not in tail


def test_an_unhandled_error_with_every_test_passing_is_shown() -> None:
    out = _excerpt(_UNHANDLED)
    assert "Cannot read properties of undefined" in out
    assert "WorkflowCanvas.search.test.ts" in out
    assert "Errors  1 error" in out


def test_the_per_group_pytest_output_shows_the_failed_test() -> None:
    out = _excerpt(_PYTEST_FAILURE)
    assert "FAILED repo_tests/x_test.py::test_y - AssertionError" in out


def test_an_unknown_shape_falls_back_to_the_tail_rather_than_nothing() -> None:
    out = _excerpt("something went wrong\nexit 3\n")
    assert "something went wrong" in out


def test_pytest_assertion_detail_and_a_cross_mark_failure_are_shown() -> None:
    out = _excerpt(_PYTEST_FAILURE.replace("FAILED", "E   assert 1 == 2\nFAILED", 1))
    assert "E   assert 1 == 2" in out
    assert "✗ src/b.test.ts > broke" in _excerpt(" ✗ src/b.test.ts > broke\n" + _FLOOR)


def test_the_excerpt_is_bounded_and_keeps_the_summary_past_the_cap() -> None:
    noisy = "".join(f" FAIL  src/t{i}.test.ts > case\n" for i in range(500))
    out = _excerpt(noisy + " Test Files  500 failed (500)\n      Tests  500 failed (500)\n" + _FLOOR)
    assert len(out.splitlines()) <= 64
    assert "Tests  500 failed (500)" in out


def test_every_report_site_uses_the_excerpt() -> None:
    """Reverting one site to a fixed tail fails here, not silently."""
    source = _HOOK.read_text(encoding="utf-8")
    calls = re.findall(r'failure_excerpt "\$(\w+)" >&2', source)
    assert sorted(calls) == ["group_output", "guard_output", "kit_output", "vitest_output"]  # + train guards #19472
    body = _FUNC.search(source).group(0)
    assert source.count("tail -25") == body.count("tail -25") == 1


#: #18579: the app logs that tests provoke on purpose, ahead of the real failures.
_LOG_NOISE = "".join(
    f"[2026-10-16T10:13:{i % 60:02d}.941Z] [ERROR] [SessionCollaboration] Failed: TypeError: boom {i}\n"
    for i in range(70)
)


def test_app_log_noise_cannot_crowd_out_the_failing_tests() -> None:
    """53 such lines once filled the cap and cut both test names (#18579)."""
    out = _excerpt(
        _LOG_NOISE
        + "     × shows the new name only after the refetch resolves 215ms\n"
        + "     × translates the collection placeholder 90ms\n"
        + " Tests  2 failed | 2879 passed (2881)\n"
        + _FLOOR
    )
    assert "× shows the new name only after the refetch resolves" in out
    assert "× translates the collection placeholder" in out
    assert "[SessionCollaboration]" not in out
    assert "Tests  2 failed | 2879 passed" in out


def test_a_long_assertion_diff_cannot_crowd_out_the_failing_test_name() -> None:
    """#18808: 60 `E   ` lines of a dict diff precede pytest's short summary; the name went missing."""
    diff = "".join(f"E     'guard-{i}': ('autobot-backend/',),\n" for i in range(80))
    output = f"{diff}=========================== short test summary info ============================\nFAILED repo_tests/x_test.py::test_y - AssertionError: scopes\n"
    out = _excerpt(output)
    assert out.splitlines()[0].startswith("FAILED repo_tests/x_test.py::test_y")


#: pytest dying outside any test (#19536): a traceback, and no test named.
_DIED = (
    "collected 40 items\n"
    "repo_tests/x_test.py::test_y PASSED\n"
    "Traceback (most recent call last):\n"
    '  File "/home/user/site-packages/_pytest/terminal.py", line 1, in write\n'
    "    self._file.write(msg)\n"
    "BlockingIOError: [Errno 11] write could not complete without blocking\n"
)


def test_an_error_outside_a_test_shows_its_traceback() -> None:
    out = _excerpt(_DIED)
    assert "Traceback (most recent call last):" in out
    assert "self._file.write(msg)" in out
    assert "BlockingIOError: [Errno 11]" in out


def test_an_error_with_no_traceback_shows_how_the_output_ended() -> None:
    out = _excerpt("repo_tests/x_test.py::test_y PASSED\nOSError: [Errno 28] No space left on device\n")
    assert "test_y PASSED" in out


def test_a_named_failure_gets_no_end_of_output_block() -> None:
    """Contrast: the end of the output is added only when nothing else says what failed."""
    assert "--- end of the output ---" not in _excerpt(_PYTEST_FAILURE)


#: The lines of the hook that run one pytest group and read its output back.
_RUN = re.compile(r'^ +group_log=\$\(mktemp\)\n(?:.*\n)*? +rm -f "\$group_log"$', re.MULTILINE)

#: A stand-in pytest: it leaves O_NONBLOCK on its own output, then prints more than a pipe holds.
_NONBLOCKING_PRINTER = (
    f"#!{sys.executable}\n"
    "import fcntl, os, sys\n"
    "fcntl.fcntl(1, fcntl.F_SETFL, fcntl.fcntl(1, fcntl.F_GETFL) | os.O_NONBLOCK)\n"
    "sys.stdout.write('x' * 2_000_000 + '\\nEND-OF-RUN\\n')\n"
)


def _printer(tmp_path: Path) -> Path:
    stand_in = tmp_path / "printer"
    stand_in.write_text(_NONBLOCKING_PRINTER, encoding="utf-8")
    stand_in.chmod(0o700)
    return stand_in


def test_the_hook_reads_all_of_a_non_blocking_runs_output(tmp_path: Path) -> None:
    match = _RUN.search(_HOOK.read_text(encoding="utf-8"))
    assert match, "the hook no longer runs a pytest group through group_log -- move this test with it"
    script = (
        f'PYTEST_PYTHON="{_printer(tmp_path)}" PYTEST_TIMEOUT=60 PYTEST_XDIST_ARGS="" group=x group_exit=0\n'
        f'{match.group(0)}\nprintf "rc=%s\\n" "$group_exit"; printf "%s\\n" "$group_output" | tail -1\n'
    )
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert done.stdout.splitlines() == ["rc=0", "END-OF-RUN"]


def test_the_same_run_into_a_pipe_nobody_drains_raises(tmp_path: Path) -> None:
    """Contrast: the stand-in really does raise on a full pipe, so the test above is not vacuous."""
    with subprocess.Popen([str(_printer(tmp_path))], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        assert child.wait(timeout=60) != 0
        assert child.stderr is not None
        assert b"BlockingIOError" in child.stderr.read()
