# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Ansible output parsing utilities for slm-backend endpoints."""

import asyncio
import json
import os
import re
import shutil
from pathlib import Path
from typing import NamedTuple

from autobot_shared.env_utils import env_int
from autobot_shared.regex_whitespace import HSPACE, NOT_WS, WS
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.security.redaction import redact_content, redact_text, safe_log_text
from autobot_shared.ssot_config import config
from autobot_shared.subprocess_reap import kill_and_reap
from services.ansible_extra_vars import port_vars
from services.code_tree_lock import TREE_BUSY_EXIT, TREE_BUSY_TEXT, reader_argv
from services.process_group import KILL_GRACE_S

# Common install locations checked when ansible-playbook isn't on PATH
# (Issue #12693 — shared between DeploymentService and PlaybookExecutor).
_COMMON_ANSIBLE_PATHS = (
    "/usr/bin/ansible-playbook",
    "/usr/local/bin/ansible-playbook",
    "/opt/ansible/bin/ansible-playbook",
)


def _find_ansible_playbook() -> str:
    """Find the ansible-playbook executable with system PATH.

    Shared by DeploymentService and PlaybookExecutor (Issue #12693, round-2
    of the #12645 dedup umbrella) — both previously carried near-identical
    copies of this search.
    """
    # First try with current PATH
    ansible_path = shutil.which("ansible-playbook")
    if ansible_path:
        return ansible_path

    # Try common system paths if not in current PATH
    for path in _COMMON_ANSIBLE_PATHS:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path

    raise FileNotFoundError("ansible-playbook not found. Install Ansible: apt install ansible")


# Inventory-level: the run as a whole targeted nothing. A per-play "skipping: no hosts matched" is
# NOT here -- a multi-play playbook prints it for every play whose group the limit leaves out, while
# the target's own plays run; the recap checks below decide whether the target ran (#19762).
_NO_HOSTS_MARKERS = (
    "Could not match supplied host pattern",
    "No inventory was parsed",
)


_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
# #21987: leading indent is horizontal only. ``^\s*`` also ate newlines, so a run of blank lines was rescanned
# from every line start (quadratic); a recap line after blank lines still matches at its own line start.
_RECAP_LINE_RE = re.compile(
    rf"^{HSPACE}*({NOT_WS}+){WS}*:{WS}*ok=(\d+){WS}+changed=\d+{WS}+unreachable=(\d+){WS}+failed=(\d+)",
    re.MULTILINE,
)


def ansible_config_env(ansible_dir) -> dict:
    """``ANSIBLE_CONFIG`` naming the repo's ansible.cfg, so its inventory settings always apply (#19475).

    The Redis ports go with it: ``inventory/group_vars/all.yml`` and the Redis role read them from the
    environment, the first outranks the generated inventory, and the SSOT may have them from ``.env`` only (#23838).
    """
    return {
        "ANSIBLE_CONFIG": str(Path(ansible_dir) / "ansible.cfg"),
        "AUTOBOT_REDIS_PORT": str(config.port.redis),
        "AUTOBOT_REDIS_TLS_PORT": str(config.tls.redis_tls_port),
    }


def ansible_subprocess_env(ansible_dir, **extra: str) -> dict:
    """The process environment plus ``ANSIBLE_CONFIG`` (and ``extra``) for an ansible-playbook child (#19475)."""
    return {**os.environ, **ansible_config_env(ansible_dir), **extra}


def ansible_exit_code(output: str, host: str | None, returncode: int | None) -> int | None:
    """``returncode``, except an exit-0 run that ``ansible_run_failure`` rejects reports 1 (#19475)."""
    return 1 if returncode == 0 and ansible_run_failure(output, host, returncode) else returncode


def _last_recap(output: str) -> dict[str, tuple[int, int, int]]:
    """``{host: (ok, unreachable, failed)}`` from the LAST PLAY RECAP of ``output``."""
    tail = output[max(output.rfind("PLAY RECAP"), 0) :]
    return {m[1]: tuple(int(n) for n in m.groups()[1:]) for m in _RECAP_LINE_RE.finditer(tail)}


def _hosts_without_a_run(output: str, hosts: list[str] | None) -> list[str]:
    """Those of ``hosts``, localhost aside, the LAST recap does not show with ok>=1."""
    recap = _last_recap(output)
    return [h for h in (hosts or ()) if h not in _LOCAL_HOSTS and recap.get(h, (0,))[0] < 1]


def limit_run_failure(output: str, limit: list[str] | None, must_run: list[str] | None = None) -> str | None:
    """Why a limited run left a required host without a task run, or None (#19762, #19766).

    A multi-play playbook skips every play whose group the limit leaves out, which is normal, so a
    run proves only what the last recap shows. Every host in ``limit`` is required unless ``must_run``
    narrows that: a caller's limit can hold rows no play targets, like self-update's co-located rows.
    Every caller names hosts; a group name is never in a recap, so it would read as a host that did not run.
    """
    absent = _hosts_without_a_run(output, limit if must_run is None else must_run)
    return f"hosts named by the limit ran no task: {absent}" if absent else None


def with_limit_proof(result: dict, limit: list[str] | None, must_run: list[str] | None = None) -> dict:
    """``result`` with an exit-0 run that ``limit_run_failure`` rejects turned into exit 1 (#19762).

    The reason LEADS the output as an ``ERROR!`` line: callers report the first fatal-looking line,
    and an exit-0 run is full of debug ``msg:`` lines that would otherwise come first. Hosts the limit
    names beyond ``must_run`` that did not run are reported at the end, and fail nothing.
    """
    if result.get("returncode") != 0:
        return result
    why = limit_run_failure(result["output"], limit, must_run)
    if why:
        return {**result, "returncode": 1, "output": f"ERROR! {why}\n{result['output']}"}
    idle = _hosts_without_a_run(result["output"], limit) if must_run is not None else []
    return (
        {**result, "output": f"{result['output']}\nNOTE: the limit also named hosts that ran no task: {idle}"}
        if idle
        else result
    )


def ansible_run_failure(output: str, host: str | None, returncode: int | None) -> str | None:
    """Why an ansible run did not prove success, or None if it did (#19475).

    ``ansible-playbook`` exits 0 when the inventory is unparsable and the play matches no
    hosts, so the exit code alone cannot prove anything ran. A run counts only if it exited
    0, printed no no-hosts marker, and the LAST PLAY RECAP shows no unreachable/failed host.
    With ``host`` (a single-target run) that host must also be listed with ok>=1; with
    ``host=None`` (multi-host or inventory-file play) there is no single target, but the
    recap must still be non-empty and list at least one host with ok>=1. The inventory-level
    no-hosts markers are matched across the WHOLE output; a per-play skip is not one (#19762).
    Returns the text to report, never an empty one: on a non-zero exit the raw output, else the reason.
    """
    if returncode == TREE_BUSY_EXIT:
        return TREE_BUSY_TEXT  # #14570: the run never started, so its output says nothing
    if returncode != 0:
        return output if output.strip() else f"ansible exited with code {returncode} and printed nothing"
    for marker in _NO_HOSTS_MARKERS:
        if marker in output:
            return f"ansible matched no hosts ({marker!r})"
    recap = _last_recap(output)
    if host is not None and host not in recap:
        return f"target host {host} is absent from the PLAY RECAP"
    if host is not None and recap[host][0] < 1:
        return f"target host {host} ran no task (ok=0)"
    if host is None and not any(counts[0] >= 1 for counts in recap.values()):
        return "no host in the PLAY RECAP ran a task (recap empty or all ok=0)"
    for name, (_ok, unreachable, failed) in recap.items():
        if unreachable or failed:
            return f"host {name} reported unreachable={unreachable} failed={failed}"
    return None


_HOST_KEY_ARGS = "ansible_ssh_common_args='-o StrictHostKeyChecking=accept-new'"


def bare_inventory_args(host: str) -> list[str]:
    """``-i "<host>,"`` plus the SSOT backend and Redis ports as extra vars (#21400, #23838).

    A bare host-list inventory has no group_vars beside it, so a role that reads ``backend_port``,
    ``backend_nginx_port`` or ``redis_port`` would see them undefined. Every command that targets one host
    this way builds its inventory arguments here, so those plays get the ports the generated inventory carries.
    """
    return ["-i", f"{host},", "-e", json.dumps(port_vars(config))]


def linked_inventory_args(inventory: Path) -> list[str]:
    """``-i <file>`` for a ``temp_inventory.single_host_inventory`` file, plus the same ports as extra vars (#15348)."""
    return ["-i", str(inventory), "-e", json.dumps(port_vars(config))]


async def run_single_host_playbook(
    ansible_dir,
    playbook_path,
    host: str,
    ssh_user: str,
    ssh_port: int,
    *,
    extra_vars: tuple[str, ...] = (),
    inventory: Path | None = None,
    timeout: float,
    **env: str,
) -> str | None:
    """Run *playbook_path* against the one *host*; return why it failed, or None when the recap proved success.

    The single-host callers (blue/green deploy and purge, replication setup and promotion) each
    built this argv, subprocess and recap check by hand (#19475). A timeout or cancellation kills
    the whole process group before re-raising, so no ansible run outlives its caller. *env* reaches the playbook
    through the subprocess environment only, never argv or disk. *inventory*, a file naming only *host*,
    replaces the bare host string for a play that reads group_vars (#15348).
    """
    where = bare_inventory_args(host) if inventory is None else linked_inventory_args(inventory)
    cmd = ["ansible-playbook", str(playbook_path), *where]
    for var in (*extra_vars, f"ansible_user={ssh_user}", f"ansible_port={ssh_port}", _HOST_KEY_ARGS):
        cmd += ["-e", var]
    process = await asyncio.create_subprocess_exec(
        *reader_argv(Path(ansible_dir), cmd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(ansible_dir),
        env=ansible_subprocess_env(ansible_dir, **env),
        start_new_session=True,  # its own process group, so a kill reaches the forked ssh workers too
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        # wait_for abandons communicate() but leaves ansible and its ssh children running (#19475).
        await kill_and_reap(process, process_group=True, terminate_first=True, bounded=True, grace=KILL_GRACE_S)
        raise
    return ansible_run_failure(stdout.decode("utf-8", errors="replace"), host, process.returncode)


def _msg_from_result_json(line: str) -> str:
    """``msg`` out of the result dict on a ``fatal:`` line, parsed as JSON.

    Ansible's default callback renders the whole result on one line:
    ``fatal: [host]: FAILED! => {"changed": false, "msg": "...", "rc": 100, ...}``

    Review finding on #14298: a regex ending at ``$`` cannot know where the
    ``msg`` value stops, so whenever ``msg`` is not the last key — which is the
    norm for ``command``/``shell``/``apt``/``pip`` tasks, since ``rc``,
    ``stderr`` and ``stdout`` all sort after it — the captured text ran on into
    the rest of the JSON. The first fix for that, stripping a trailing ``}``,
    was the same mistake one size smaller: it truncated any message whose own
    text ends in a brace.

    Parsing removes both failure modes rather than trading between them.
    """
    start = line.find("{")
    if start == -1:
        return ""
    blob = line[start:]
    try:
        result = json.loads(blob)
    except (ValueError, TypeError):
        return ""
    if not isinstance(result, dict):
        return ""
    msg = result.get("msg")
    return str(msg).strip() if msg else ""


def _msg_from_following_lines(lines: list[str]) -> str:
    """``msg`` from the lines under a ``fatal:``, where a callback pretty-prints the result over several."""
    for line in lines:
        # Greedy to end-of-line, trimmed in Python, so the match never backtracks (CodeQL py/polynomial-redos).
        msg_match = re.search(r'"?msg"?\s*[:=]\s*(.*)', line.strip())
        if msg_match:
            return msg_match.group(1).strip().strip(",").strip("'\"")
    return ""


# The one reader of "which task failed" (#24416). It reads the callback's own lines, which start at column 0.
_TASK_HEADERS = ("TASK [", "RUNNING HANDLER [")
_NEXT_RESULT = ("ok:", "changed:", "skipping:", "PLAY")  # a later "...ignoring" is not about the failure above
_FAILED_LINE = re.compile(r"(?P<kind>fatal|failed): \[(?P<host>[^\]]+)\](?P<rest>.*)")


class FailedTask(NamedTuple):
    """A failure that nothing handled: of one task, or of one loop with its first failed item."""

    task: str  # "" when the output names no task before it
    host: str  # as printed, so a delegated task reads "host -> delegate"
    unreachable: bool
    line: str
    detail: str  # the result record, over several lines when the callback printed it so


def _header_name(line: str) -> str:
    end = line.rfind("]")  # a task name may hold brackets of its own
    return line[line.index("[") + 1 : end if end >= 0 else None].strip()


def _record_detail(lines: list[str], index: int, is_item: bool) -> str:
    """The result record of the failure at *index*: the rest of its line and the indented lines under it."""
    mark = ") => " if is_item else " => "
    at = lines[index].find(mark)
    first = lines[index][at + len(mark) :].rstrip() if at >= 0 else ""
    if first.endswith("}"):
        return first
    record = [first]
    for position in range(index + 1, len(lines)):
        line = lines[position]
        if line.startswith(" "):
            record.append(line)
            continue
        if line == "}":
            record.append(line)
        break
    return "\n".join(record)


class _FailureScan:
    """The state of one pass over the output of a run, or of several runs one after another."""

    def __init__(self) -> None:
        self.task = ""
        self.number = 0
        self.open: dict[str, dict[tuple[int, int], tuple]] = {}  # host -> failures its recap has not counted yet
        self.counted: list[tuple] = []  # (line index, task, host, unreachable, is a loop item)
        self.fatal: tuple[str, tuple[int, int]] | None = None  # may still be followed by "...ignoring"
        self.items: set[tuple[str, tuple[int, int]]] = set()  # loops say "...ignoring" once, after all items

    def header(self, line: str) -> None:
        self.task, self.number = _header_name(line), self.number + 1
        self.fatal, self.items = None, set()

    def failure(self, index: int, line: str) -> None:
        found = _FAILED_LINE.match(line)
        if found is None:
            return
        rest = found["rest"]
        is_item = found["kind"] == "failed" and rest.startswith(" (item=")
        if found["kind"] == "failed" and not is_item and not rest.startswith(": FAILED!"):
            return
        host = found["host"].split(" -> ")[0]
        key = (self.number, -1 if is_item else index)  # the items of one loop are one failed task
        record = (index, self.task, found["host"], rest.startswith(": UNREACHABLE!"), is_item)
        self.open.setdefault(host, {}).setdefault(key, record)
        if is_item:
            self.items.add((host, key))
        else:
            self.fatal = (host, key)

    def ignored(self) -> None:
        for host, key in self.items | ({self.fatal} if self.fatal else set()):
            self.open.get(host, {}).pop(key, None)
        self.fatal, self.items = None, set()

    def recap(self, host: str, unreachable: int, failed: int) -> None:
        """Keep only as many failures as the recap counts: a rescued one is not counted, and came first."""
        records = list(self.open.pop(host, {}).values())
        for kind, count in ((False, failed), (True, unreachable)):
            of_kind = [record for record in records if record[3] is kind]
            self.counted += of_kind[max(0, len(of_kind) - count) :]


def failed_tasks(output: str) -> list[FailedTask]:
    """Every failure of *output* that nothing handled, in the order it happened.

    Ignored and rescued failures are left out; a failed loop counts once; a handler is a task like any other.
    A log cut before its recap cannot show a rescue yet, so every failure not marked ignored counts until the
    recap arrives: naming a rescued one for a while is better than hiding a real one.
    """
    lines = output.splitlines()
    scan = _FailureScan()
    for index, line in enumerate(lines):
        if line.startswith(_TASK_HEADERS):
            scan.header(line)
        elif line.startswith(("fatal: [", "failed: [")):
            scan.failure(index, line)
        elif line.startswith("...ignoring"):
            scan.ignored()
        elif line.startswith(_NEXT_RESULT):
            scan.fatal = None
        elif " ok=" in line and (recap := _RECAP_LINE_RE.match(line)):
            scan.recap(recap[1], int(recap[3]), int(recap[4]))
    for records in scan.open.values():
        scan.counted += records.values()
    return [
        FailedTask(task, host, unreachable, lines[index], _record_detail(lines, index, is_item))
        for index, task, host, unreachable, is_item in sorted(scan.counted)
    ]


def _failure_text(failed: FailedTask) -> str:
    record = failed.detail.split("\n")
    # #14298: a JSON record is parsed whole, on one line or several; else the message is on a line of its own.
    msg = _msg_from_result_json(failed.detail) or _msg_from_following_lines(record[1:10])
    verdict = "unreachable" if failed.unreachable else "failed"
    task_part = f' at "{failed.task}"' if failed.task else ""
    msg_part = f": {msg}" if msg else ""
    return f"{failed.host} {verdict}{task_part}{msg_part}"


def failure_line(failed: FailedTask) -> str:
    """The failure's own line, or its sentence when the record spans several lines and the line ends in a brace."""
    line = failed.line.strip()
    return _failure_text(failed) if line.endswith("{") else line


def _extract_failure_summary(output: str) -> str:
    """The failed hosts, tasks and messages of *output* as one sentence, or "" when nothing failed.

    Users see e.g. '<host-ip> failed at "Common | Update apt cache":
    Failed to update apt cache: unknown reason' instead of 'exit code 2'.
    """
    failed = failed_tasks(output)
    if not failed:
        return ""

    # Count hosts and failures separately: one host failing three tasks must not read as "3 hosts failed".
    host_count = len({failure.host for failure in failed})
    failure_count = len(failed)
    h_noun = "host" if host_count == 1 else "hosts"
    if failure_count == host_count:
        headline = f"{host_count} {h_noun} failed"
    else:
        f_noun = "failure" if failure_count == 1 else "failures"
        headline = f"{failure_count} {f_noun} on {host_count} {h_noun}"
    return f"{headline} \u2014 " + "; ".join(_failure_text(failure) for failure in failed)


def parse_unreachable_hosts(output: str) -> list[str]:
    """Hostnames ansible reported as UNREACHABLE, in order of appearance.

    Ansible distinguishes *unreachable* from *failed*, and the difference is
    the whole answer to "is this node down, or is the deploy broken?" — #14297
    needs it to tell a node that cannot be contacted from one that is merely
    unhealthy.

    Moved here from ``api/updates.py`` (#1816) so ``api/code_sync.py`` can use
    it without importing another api module.
    """
    return list(dict.fromkeys(failed.host for failed in failed_tasks(output or "") if failed.unreachable))


# How much raw output to fall back to when nothing parseable is found. From the
# END of the run: ansible's first lines are its preamble, so a head slice
# reliably returns deprecation warnings and nothing else (#14298).
PLAYBOOK_FAILURE_TAIL_CHARS = env_int("AUTOBOT_PLAYBOOK_FAILURE_TAIL_CHARS", 500)


def summarize_playbook_failure(output: str, tail_chars: int | None = None) -> str:
    """Return the useful part of a failed playbook's output.

    ``_extract_failure_summary`` first — it names the host, the task and the
    ``msg``, which is what an operator needs. When it finds nothing parseable
    (a run that died before any task, a non-ansible error), fall back to the
    **tail**.

    #14298: every caller previously did ``output[:500]``, which is ansible's
    banner. A code-sync node failure reported itself as a DEFAULT_GATHER_SUBSET
    deprecation warning while the actual cause — a pip resolution conflict —
    sat at the end of the output, uncut. That is worse than no message: it
    reads as a diagnosis and points somewhere unrelated.

    Args:
        output: full stdout/stderr of the playbook run.
        tail_chars: fallback size; defaults to PLAYBOOK_FAILURE_TAIL_CHARS.

    Returns:
        A summary, or the tail of the output, or a fixed string when there is
        no output at all.
    """
    summary = _extract_failure_summary(output or "")
    if summary:
        return summary
    text = (output or "").strip()
    if not text:
        return "playbook failed with no output"
    limit = PLAYBOOK_FAILURE_TAIL_CHARS if tail_chars is None else tail_chars
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


#: Longest text of a failed run in one log line: the host, the task and ansible's message, or the end of the output.
RUN_FAILURE_LOG_MAX_CHARS = 2000


class AnsibleRunFailed(RuntimeError):
    """A run that did not prove success; its text is what ansible printed."""


def require_run_success(output: str, host: str | None, returncode: int | None, failure: str) -> None:
    """Raise ``AnsibleRunFailed``, led by *failure*, unless ``ansible_run_failure`` finds nothing wrong."""
    if problem := ansible_run_failure(output, host, returncode):
        raise AnsibleRunFailed(f"{failure}:\n{problem}")


def failure_log_text(exc: BaseException) -> str:
    """*exc* for a log line: a failed run's task and message, any other failure's class and place (#23989).

    The credentials in ansible's text are masked, and before the output is cut: a cut could part a value from the
    key it is recognised by.
    """
    if not isinstance(exc, AnsibleRunFailed):
        return describe_failure(exc)
    text = str(exc)
    summary = _extract_failure_summary(text) or summarize_playbook_failure(redact_text(redact_content(text)))
    return safe_log_text(summary, max_chars=RUN_FAILURE_LOG_MAX_CHARS)
