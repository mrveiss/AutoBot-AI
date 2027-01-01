# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One read-only answer to "what happened in the last update?" (#19962).

Built from the self-update log, through the reader that already survives an SLM restart and log
rotation. Raw Ansible output can still name paths and hosts that no redactor recognises, so the route is
admin-only; each value is redacted whole and only then cut, because a cut inside a secret leaves a fragment
no pattern matches.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from pathlib import Path
from typing import Any, Iterable, Iterator

from autobot_shared.secret_redaction import redact_content, redact_text
from services.self_update_log_reader import TASK_LINE, _read_log_text, read_self_update_verdict

#: A failed task (`fatal: [host]: FAILED! => {...}`) or one failed item of a loop (`failed: [host] (item=x) => {...}`).
#: The record is JSON on one line; an `assert` prints it over several, closed by a `}` at the line start.
_FAILURE_LINE = re.compile(
    r"^(?:fatal|failed): \[(?P<host>[^\]]+)\](?:: FAILED!| (?P<item>\(item=.*?\))) => "
    r"(?P<detail>\{\n(?: .*\n)*\}|.*)$",
    re.MULTILINE,
)
_IGNORED = "...ignoring"  # the callback's own line under a failure that `ignore_errors` let pass
_ERROR_LIMIT = 2000
#: A step that could not be done but did not fail the update prints its message with this prefix.
_WARNING_MESSAGE = re.compile(r'"msg": "(WARNING: (?:[^"\\]|\\.)*)"')
_WARNING_LIMIT = 20


def _safe(text: str) -> str:
    """Both redactors: name-keyed for `name=value`, content-shaped for URLs and key blocks. Then the bound."""
    return redact_content(redact_text(text))[-_ERROR_LIMIT:]


def _error_text(detail: str) -> str:
    """The message in Ansible's failure record, or the raw record when it is not JSON."""
    try:
        record = json.loads(detail)
    except ValueError:
        return detail
    parts = [str(record[key]) for key in ("msg", "stderr") if record.get(key)]
    return "\n".join(parts) or detail


def _was_ignored(log_text: str, failure: re.Match[str], task_end: int) -> bool:
    """True when `ignore_errors` let it pass: said right after the record, or for a loop once all its items ran."""
    if failure.group("item"):
        return f"\n{_IGNORED}" in log_text[failure.end() : task_end]
    return log_text.startswith(f"\n{_IGNORED}", failure.end())


def _host_recap(log_text: str, host: str, start: int) -> re.Match[str] | None:
    """The host's next line in a play recap, which counts its failures without the ignored and rescued ones."""
    return re.compile(rf"^{re.escape(host)}\s+: ok=\d+.*\bfailed=(\d+)", re.MULTILINE).search(log_text, start)


def _real_failures(log_text: str, tasks: list[re.Match[str]]) -> Iterator[tuple[int, re.Match[str]]]:
    """Each failure that nothing handled, with the number of its task (-1 when the log names none) (#23661).

    A rescued failure looks like a real one. The recap tells them apart by count: a real failure ends the
    host's run, so of the host's failed tasks only the last ``failed=`` ones are real. Without a recap the
    run was cut, and every failure that was not ignored counts.
    """
    starts = [task.start() for task in tasks] + [len(log_text)]
    runs: dict[tuple[str, int], dict[int, re.Match[str]]] = {}
    counted: dict[tuple[str, int], int] = {}
    for failure in _FAILURE_LINE.finditer(log_text):
        number = bisect_right(starts, failure.start()) - 1
        if _was_ignored(log_text, failure, starts[number + 1]):
            continue
        host = failure.group("host").split(" -> ")[0]
        recap = _host_recap(log_text, host, failure.end())
        run = (host, recap.start() if recap else -1)
        runs.setdefault(run, {}).setdefault(number, failure)  # the items of one loop are one failed task
        if recap:
            counted[run] = int(recap.group(1))
    for run, failed in runs.items():
        yield from list(failed.items())[max(0, len(failed) - counted.get(run, len(failed))) :]


def _decoded(message: str) -> str:
    """A message captured from Ansible's JSON output, without its escapes."""
    try:
        return str(json.loads(f'"{message}"'))
    except ValueError:
        return message


def output_warnings(output: str) -> list[str]:
    """What Ansible's *output* says was left undone, decoded, redacted and bounded."""
    return [_safe(_decoded(found)) for found in _WARNING_MESSAGE.findall(output)[:_WARNING_LIMIT]]


def first_failure(log_text: str) -> dict[str, str] | None:
    """The task that failed first and its error; later failures usually follow from it."""
    tasks = list(TASK_LINE.finditer(log_text))
    found = min(_real_failures(log_text, tasks), key=lambda real: real[1].start(), default=None)
    if found is None:
        return None
    number, failure = found
    return {
        "task": _safe(tasks[number].group("name")) if number >= 0 else "unknown",
        "error": _safe(_error_text(failure.group("detail"))),
    }


def _deploy_run(run: Any) -> dict[str, Any]:
    return {
        "node_id": run.node_id,
        "roles": run.roles or [],
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "error": _safe(run.error) if run.error else None,
    }


def build_update_report(
    log_path: Path, target_commit: str | None, deploy_runs: Iterable[Any], run_alive: bool | None = None
) -> dict[str, Any]:
    """The last update's target, how far it got, its result, what failed, and the role deploys around it."""
    verdict = read_self_update_verdict(log_path, run_alive=run_alive)
    source = _read_log_text(log_path)
    failure = first_failure(source.text) if source.text else None
    return {
        "target_commit": target_commit,
        "run_started_at": verdict.run_started_at,
        "log_present": verdict.log_present,
        "finished": verdict.complete,
        "last_stage": _safe(verdict.plays_seen[-1]) if verdict.plays_seen else None,
        "failed_hosts": verdict.failed_hosts,
        "unreachable_hosts": verdict.unreachable_hosts,
        "from_rotated_log": verdict.from_rotated_log,
        "log_unreadable": source.unreadable,
        "summary": _safe(verdict.reason or ""),
        "failed_task": failure["task"] if failure else None,
        "error": failure["error"] if failure else None,
        "warnings": output_warnings(source.text or ""),
        "deploy_runs": [_deploy_run(run) for run in deploy_runs],
    }
