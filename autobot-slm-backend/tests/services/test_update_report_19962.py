# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The update report names a failed task, including from a rotated log, and carries no secret (#19962)."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from autobot_shared.fake_credentials import pem_marker
from services import ansible_utils


def _load_report():
    """Load both modules for real, past the conftest's session-global services stub."""
    root = Path(__file__).resolve().parents[2] / "services"
    saved = {
        name: sys.modules.get(name) for name in ("autobot_shared.logging_manager", "services.self_update_log_reader")
    }
    sys.modules["autobot_shared.logging_manager"] = MagicMock()
    try:
        modules = []
        for stem, name in (
            ("self_update_log_reader", "services.self_update_log_reader"),
            ("update_report", "_ur_19962"),
        ):
            spec = importlib.util.spec_from_file_location(name, root / f"{stem}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            modules.append(module)
        return modules[1]
    finally:
        for name, value in saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


_report = _load_report()
build_update_report, first_failure = _report.build_update_report, _report.first_failure

_SECRET = "hunter2-very-secret"  # pragma: allowlist secret
_FATAL = "fatal: [node]: FAILED! => " + json.dumps(
    {
        "msg": "non-zero return code",
        "stderr": f"Cannot uninstall uvicorn; password={_SECRET}",
    }  # pragma: allowlist secret
)
_LOG = f"""SELF-UPDATE RUN STARTED 2026-10-30T08:50:00+00:00
PLAY [Play 1 - Update SLM Server First] ****
TASK [earlier task] ****
ok: [node]
TASK [[PLAY 1] SLM | Install Python dependencies] ****
{_FATAL}
PLAY RECAP ****
node : ok=109 changed=17 unreachable=0 failed=1 skipped=77
"""


def test_a_failed_task_in_a_rotated_log_is_named(tmp_path):
    live = tmp_path / "self-update.log"
    live.write_text("", encoding="utf-8")
    (tmp_path / "self-update.log.1").write_text(_LOG, encoding="utf-8")
    report = build_update_report(live, "abc123", [])
    assert report["from_rotated_log"] is True
    assert report["failed_task"] == "[PLAY 1] SLM | Install Python dependencies"
    assert "Cannot uninstall uvicorn" in report["error"]
    assert report["last_stage"] == "Play 1 - Update SLM Server First"
    assert report["failed_hosts"] == 1 and report["finished"] is True
    assert report["target_commit"] == "abc123"


def test_no_secret_leaves_in_the_error_or_a_deploy_run(tmp_path):
    log = tmp_path / "self-update.log"
    log.write_text(_LOG, encoding="utf-8")
    run = types.SimpleNamespace(
        node_id="n1",
        roles=["backend"],
        status="failed",
        started_at=datetime(2026, 10, 30, tzinfo=timezone.utc),
        error=f"password={_SECRET}",  # pragma: allowlist secret
    )
    assert _SECRET not in json.dumps(build_update_report(log, None, [run]))


def test_a_clean_run_names_no_failure_and_a_missing_log_says_so(tmp_path):
    assert first_failure("PLAY [x] ****\nTASK [y] ****\nok: [n]\n") is None
    report = build_update_report(tmp_path / "absent.log", None, [])
    assert report["log_present"] is False and report["failed_task"] is None


_PEM_BEGIN = pem_marker()
_PEM_END = pem_marker("END")


def test_the_shapes_a_raw_error_can_carry_do_not_leave():
    for leak, secret in (
        ("postgres://admin:%s@db/x" % _SECRET, _SECRET),  # pragma: allowlist secret
        ('{"password": "%s"}' % _SECRET, _SECRET),  # pragma: allowlist secret
        ("%s\n%s\n%s" % (_PEM_BEGIN, _SECRET, _PEM_END), _SECRET),
        ("api_key=%s" % _SECRET, _SECRET),
    ):
        log = "TASK [t] ****\nfatal: [n]: FAILED! => not json " + leak.replace("\n", " ") + "\n"
        failure = first_failure(log)
        assert secret not in failure["error"], leak


def test_redaction_runs_before_the_cut_so_a_secret_at_the_edge_cannot_survive():
    padding = "x" * _report._ERROR_LIMIT
    error = _report._safe("api_key=%s %s" % (_SECRET, padding))
    assert _SECRET not in error and len(error) == _report._ERROR_LIMIT


def test_a_task_name_or_stage_carrying_a_secret_is_redacted(tmp_path):
    """Every value from the log goes through the redactors, not only the error."""
    log = tmp_path / "self-update.log"
    log.write_text(
        f"PLAY [deploy password={_SECRET}] ****\n"  # pragma: allowlist secret
        f"TASK [login token={_SECRET}] ****\n"  # pragma: allowlist secret
        'fatal: [n]: FAILED! => {"msg": "x"}\n',
        encoding="utf-8",
    )
    assert _SECRET not in json.dumps(build_update_report(log, None, []))


def test_a_warning_that_did_not_fail_the_update_is_listed(tmp_path):
    log = tmp_path / "update.log"
    log.write_text(
        "SELF-UPDATE RUN STARTED 2026-10-30T08:50:00+00:00\n"
        "TASK [[PLAY 2] Backend | Warn that the media libraries are missing (#23661)] ****\n"
        'ok: [node] => {\n    "msg": "WARNING: optional media libraries were not installed on node"\n}\n',
        encoding="utf-8",
    )
    report = build_update_report(log, None, [])
    assert report["warnings"] == ["WARNING: optional media libraries were not installed on node"]
    assert report["failed_task"] is None


def _run_with_media_fatal(recap: str, later: str = "") -> str:
    return (
        "TASK [Backend | Install media libraries (#23661)] ****\n"
        'fatal: [node]: FAILED! => {"msg": "Timed out after 600 second(s)."}\n'
        f"{later}PLAY RECAP ****\n{recap}\n"
    )


def test_a_failure_that_a_rescue_handled_is_not_the_failed_task():
    handled = "node : ok=9 changed=1 unreachable=0 failed=0 skipped=2 rescued=1 ignored=0"
    assert first_failure(_run_with_media_fatal(handled)) is None
    other = 'TASK [Real failure] ****\nfatal: [db]: FAILED! => {"msg": "x"}\n'
    recap = f"db : ok=1 changed=0 unreachable=0 failed=1 skipped=0 rescued=0 ignored=0\n{handled}"
    assert first_failure(_run_with_media_fatal(recap, other))["task"] == "Real failure"


def _task(name: str, *lines: str) -> str:
    return "\n".join((f"TASK [{name}] ****", *lines)) + "\n"


_NODE_FATAL = 'fatal: [node]: FAILED! => {"msg": "x"}'


def _recap(failed: int, rescued: int = 0, ignored: int = 0) -> str:
    return (
        "PLAY RECAP ****\n"
        f"node : ok=9 changed=1 unreachable=0 failed={failed} skipped=2 rescued={rescued} ignored={ignored}\n"
    )


def test_an_ignored_failure_is_not_named_when_the_same_host_fails_later():
    log = _task("mark synced", _NODE_FATAL, "...ignoring") + _task("verify", _NODE_FATAL)
    assert first_failure(log + _recap(failed=1, ignored=1))["task"] == "verify"
    assert first_failure(log)["task"] == "verify", "also while the run has no recap yet"


def test_a_rescued_failure_is_not_named_when_the_same_host_fails_later():
    log = _task("media", _NODE_FATAL) + _task("warn", "ok: [node]") + _task("verify", _NODE_FATAL)
    assert first_failure(log + _recap(failed=1, rescued=1))["task"] == "verify"


def test_the_items_of_a_loop_are_one_failed_task():
    items = [f'failed: [node] (item={item}) => {{"msg": "x"}}' for item in ("a", "b (c)")]
    rescued = _task("rescued loop", *items) + _task("verify", _NODE_FATAL)
    assert first_failure(rescued + _recap(failed=1, rescued=1))["task"] == "verify"
    ignored = _task("ignored loop", items[0], "ok: [node] => (item=d)", items[1], "...ignoring")
    assert first_failure(ignored + _recap(failed=0, ignored=1)) is None
    assert first_failure(_task("loop", *items) + _recap(failed=1))["task"] == "loop"


def test_a_failed_assert_prints_its_record_over_several_lines():
    record = ' => {\n    "assertion": "item == 1",\n    "changed": false,\n    "msg": "not \\"ready\\"\\nnext"\n}'
    single, item = f"fatal: [node]: FAILED!{record}", f"failed: [node] (item=2){record}"
    assert first_failure(_task("check", single)) == {"task": "check", "error": 'not "ready"\nnext'}
    assert first_failure(_task("loop", item) + _recap(failed=1)) == {"task": "loop", "error": 'not "ready"\nnext'}
    ignored = _task("ignored", single, "...ignoring") + _task("ignored loop", item, "...ignoring")
    assert first_failure(ignored) is None, "also while the run has no recap yet"
    assert first_failure(ignored + _task("verify", _NODE_FATAL))["task"] == "verify"


def test_the_failure_of_an_earlier_run_in_the_log_is_counted_by_its_own_recap():
    earlier = _task("first run", _NODE_FATAL) + _recap(failed=1)
    later = _task("handled", _NODE_FATAL) + _recap(failed=0, rescued=1)
    assert first_failure(earlier + later)["task"] == "first run"
    assert first_failure(later + earlier)["task"] == "first run"


def test_a_failure_is_named_while_its_run_has_no_recap_yet():
    log = _run_with_media_fatal("").split("PLAY RECAP")[0]
    assert first_failure(log)["task"] == "Backend | Install media libraries (#23661)"


def test_a_warning_is_shown_without_its_json_escapes(tmp_path):
    log = tmp_path / "update.log"
    log.write_text('ok: [node] => {\n    "msg": "WARNING: pip said \\"no\\"\\nretry"\n}\n', encoding="utf-8")
    assert build_update_report(log, None, [])["warnings"] == ['WARNING: pip said "no"\nretry']


def _bad(host: str, msg: str = "boom", verdict: str = "FAILED") -> str:
    return f'fatal: [{host}]: {verdict}! => {{"msg": "{msg}"}}'


def _ran(host: str, failed: int = 0, unreachable: int = 0) -> str:
    return f"{host} : ok=3 changed=1 unreachable={unreachable} failed={failed} skipped=0 rescued=1 ignored=0"


def _log(*lines: str) -> str:
    return "\n".join(lines) + "\n"


_ITEMS = [f'failed: [a] (item={name}) => {{"msg": "bad {name}"}}' for name in ("x", "y (z)")]
_HANDLER = "RUNNING HANDLER [role : restart [main] service] ****"

#: (log, the summary both pages show, the task the update report names) -- one rule of the reader each (#24416).
_SAMPLES = {
    "ignored": (
        _log("TASK [probe] ***", _bad("a", "no marker"), "...ignoring", "TASK [install] ***", _bad("a")),
        '1 host failed \u2014 a failed at "install": boom',
        "install",
    ),
    "rescued": (
        _log("TASK [try] ***", _bad("a"), "TASK [verify] ***", _bad("a", "real"), "PLAY RECAP ***", _ran("a", 1)),
        '1 host failed \u2014 a failed at "verify": real',
        "verify",
    ),
    "loop-items": (
        _log("TASK [loop] ***", *_ITEMS, "PLAY RECAP ***", _ran("a", 1)),
        '1 host failed \u2014 a failed at "loop": bad x',
        "loop",
    ),
    "unreachable": (
        _log("TASK [facts] ***", _bad("a", "no route", "UNREACHABLE"), "PLAY RECAP ***", _ran("a", unreachable=1)),
        '1 host failed \u2014 a unreachable at "facts": no route',
        "facts",
    ),
    "handler": (
        _log("TASK [copy] ***", "changed: [a]", _HANDLER, _bad("a")),
        '1 host failed \u2014 a failed at "role : restart [main] service": boom',
        "role : restart [main] service",
    ),
    "several-hosts": (
        _log("TASK [try] ***", _bad("a"), "TASK [end] ***", _bad("b -> c"), "PLAY RECAP ***", _ran("a"), _ran("b", 1)),
        '1 host failed \u2014 b -> c failed at "end": boom',
        "end",
    ),
    "cut-before-the-recap": (
        _log("TASK [try] ***", _bad("a"), "TASK [verify] ***", _bad("a"), "PLAY RECAP ***", "a : ok=3 changed=1 unre"),
        '2 failures on 1 host \u2014 a failed at "try": boom; a failed at "verify": boom',
        "try",
    ),
    "every-failure-handled": (
        _log("TASK [try] ***", *_ITEMS, "ok: [a] => (item=w)", "...ignoring", _bad("b"), "PLAY RECAP ***", _ran("b")),
        "",
        None,
    ),
}


@pytest.mark.parametrize("log, summary, task", _SAMPLES.values(), ids=list(_SAMPLES))
def test_the_summary_and_the_report_read_the_same_failures(log, summary, task):
    assert ansible_utils._extract_failure_summary(log) == summary
    named = first_failure(log)
    assert (named and named["task"]) == task


def test_an_ignored_unreachable_host_is_not_listed():
    ignored = _log("TASK [probe] ***", _bad("a", "x", "UNREACHABLE"), "...ignoring")
    assert ansible_utils.parse_unreachable_hosts(ignored + _log(_bad("b", "x", "UNREACHABLE"))) == ["b"]
