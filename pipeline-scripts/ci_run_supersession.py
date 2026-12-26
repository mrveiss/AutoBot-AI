# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concurrency-group supersession for workflow runs (#13439).

``concurrency.cancel-in-progress: true`` reaps an *in-progress* predecessor and
never a *queued* one. When no runner picks a run up, that predecessor never
reaches in-progress, keeps holding ``${{ github.workflow }}-${{ github.ref }}``,
and every successor sits ``pending`` with an empty ``jobs`` array until a human
runs ``force-cancel`` — ``cancel`` demonstrably does not clear the state.

**This module reports; it does not cancel, and that is a decision rather than an
omission.** Three reasons, in order of weight:

1. The only workflow that runs this selection — ``self-hosted-runner-health.yml``
   — holds ``permissions: actions: read``. A ``force-cancel`` POST from it would
   fail with 403, so an "acting" implementation shipped today would be a
   destructive code path that has never once executed.
2. #13439's own acceptance list requires the self-modifying-PR guard in the
   workflow to drop the cancelling pass to ``--dry-run``. A cancel path landed
   without that guard is exactly the failure the issue warns about: a wrong
   supersession predicate cancelling a live required check repo-wide.
3. Repository rule: an agent proposes a destructive action and a human approves
   it. Naming the run ids and the exact remediation is the proposal.

What the selection buys even without cancelling is a distinction the starvation
probe could not previously draw. "Runs are queued and nothing is executing" is
produced by two conditions that want *opposite* actions — a saturated pool, where
the answer is wait, and a wedged concurrency group, where waiting is forever —
and the probe reported them with the same sentence
(``docs/developer/MEASUREMENT_DISCIPLINE.md``, family D).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Protocol, Sequence, Set, Tuple

# Deliberately narrower than the watchdog's ``UNSTARTED_RUN_STATUSES``. A run
# holding a concurrency group while a newer one waits is ``queued`` or
# ``pending``. ``waiting`` and ``requested`` are approval gates — a human or a
# policy has yet to release them — and force-cancelling those would destroy work
# nobody has decided about rather than clearing a stuck queue.
STUCK_QUEUE_STATUSES = frozenset({"queued", "pending"})

# The statuses fetched to JUDGE supersession, which is a wider set than the ones
# eligible to BE superseded, and the difference is load-bearing. "Superseded"
# is a claim that something newer exists, so a population of ``queued`` alone
# would make the newest queued run look like the newest run in its group and
# silently under-report. ``completed`` is excluded on purpose: a finished run has
# released the group, and the hundreds of parked completed runs this repository
# carries would dominate the page and hide the live ones.
SUPERSESSION_POPULATION_STATUSES: Tuple[str, ...] = ("queued", "pending", "in_progress")

# How many superseded runs one report names. A cap on the OUTPUT, not on the
# finding: the count reported is the count found, and only the per-run lines are
# truncated — see :func:`superseded_report_lines`.
DEFAULT_SUPERSEDED_REPORTED = 20


class RunLister(Protocol):
    """The one method :func:`collect_supersession_population` needs of an API."""

    def recent_runs(self, per_page: int = 100, run_status: str = "") -> List[Dict[str, Any]]: ...


def parse_ts(value: Optional[str]) -> Optional[datetime]:
    """Parse a GitHub ISO-8601 timestamp into an aware UTC datetime."""
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def age_minutes(value: Optional[str], now: datetime) -> Optional[float]:
    """Minutes elapsed between the timestamp *value* and *now*."""
    parsed = parse_ts(value)
    if parsed is None:
        return None
    return (now - parsed).total_seconds() / 60.0


def run_is_same_repo(run: Dict[str, Any], repository: str) -> bool:
    """True when the run's head branch lives in *repository* rather than a fork."""
    head_repository = run.get("head_repository") or {}
    return str(head_repository.get("full_name") or "") == repository


# Events whose ``github.ref`` is ``refs/pull/<n>/merge`` (or the base ref, for
# ``pull_request_target``) rather than the head branch.
PULL_REQUEST_EVENTS = frozenset({"pull_request", "pull_request_target"})

# A workflow-level ``concurrency:`` key, at column 0. Job-level concurrency is
# indented, and is deliberately not matched: it holds a job, not the run, so a
# queued predecessor *run* is not blocked by it and is never "superseded".
WORKFLOW_CONCURRENCY_RE = re.compile(r"^concurrency\s*:", re.MULTILINE)
WORKFLOW_SUFFIXES = frozenset({".yml", ".yaml"})


def declares_workflow_concurrency(text: str) -> bool:
    """True when the workflow declares a top-level ``concurrency:`` group (#18036)."""
    return WORKFLOW_CONCURRENCY_RE.search(text) is not None


def workflow_paths_matching(directory: str, predicate: Callable[[str], bool]) -> Optional[Set[str]]:
    """Posix paths of the workflow files in *directory* whose text satisfies *predicate*.

    The one loader behind every "which workflows declare X" question. ``None``
    means the directory could not be read, and the caller then does not filter;
    an unreadable file is kept for the same reason, since the absence of X
    cannot be shown.
    """
    try:
        files = sorted(p for p in Path(directory).iterdir() if p.suffix in WORKFLOW_SUFFIXES)
    except OSError:
        return None
    paths: Set[str] = set()
    for path in files:
        try:
            matches = predicate(path.read_text(encoding="utf-8"))
        except OSError:
            matches = True
        if matches:
            paths.add(path.as_posix())
    return paths


# The ``group:`` value of a workflow-level ``concurrency:`` block: the column-0 key, then every indented or blank
# or comment line under it, up to the next column-0 key.
_CONCURRENCY_BLOCK_RE = re.compile(r"^concurrency\s*:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", re.MULTILINE)
_GROUP_VALUE_RE = re.compile(r"^[ \t]+group\s*:\s*(.+)$", re.MULTILINE)
_PUSH_ONLY_SHA_RE = re.compile(r"github\.event_name\s*==\s*'push'\s*&&\s*github\.sha")
_RUN_SPECIFIC_RE = re.compile(r"github\.event_name\s*==\s*'(\w+)'\s*&&\s*github\.run_id")
_WORKFLOW_NAME_RE = re.compile(r"^name\s*:\s*(.+?)\s*$", re.MULTILINE)
_RUN_NAME_RE = re.compile(r"^run-name\s*:\s*(.+?)\s*$", re.MULTILINE)
_ENDS_IN_REF_RE = re.compile(r"\|\|\s*github\.ref\s*\}\}\s*$")
_ENDS_IN_WORKFLOW_RE = re.compile(r"\|\|\s*github\.workflow\s*\}\}[\"']?$")


def run_specific_group_events(text: str) -> FrozenSet[str]:
    """Events whose group is keyed on ``github.run_id`` (``github.event_name == 'X' && github.run_id``).

    Every run of such an event holds a group of its own, so none supersedes another, even on one commit.
    """
    block = _CONCURRENCY_BLOCK_RE.search(text)
    group = _GROUP_VALUE_RE.search(block.group(1)) if block else None
    return frozenset(_RUN_SPECIFIC_RE.findall(group.group(1))) if group else frozenset()


def input_keyed_group_events(text: str) -> FrozenSet[str]:
    """Events whose group depends on a dispatch ``inputs.*`` value, so the run alone does not name its group.

    ``coverage.yml`` holds ``pr-<N>`` when ``inputs.pr_number`` is set and a per-commit group otherwise; the
    run record carries no inputs. Such a dispatch is ambiguous, so it is treated as its own group rather than
    guessed to share the commit's (#22946 review).
    """
    block = _CONCURRENCY_BLOCK_RE.search(text)
    group = _GROUP_VALUE_RE.search(block.group(1)) if block else None
    return frozenset({"workflow_dispatch"}) if group and "inputs." in group.group(1) else frozenset()


def ref_fallback_title(text: str) -> Optional[str]:
    """The run name a dispatch with empty inputs gets, when its group then falls back to ``github.ref``.

    ``import-hermeticity-sweep.yml`` names a dispatch ``PR #<n> @ ..`` or, with no ``pr_number``, the workflow
    name (``|| github.workflow``), and its group falls back the same way to ``|| github.ref``. A dispatch titled
    with the workflow name therefore holds the ref group, so two on one ref are a group (#23061 review). ``None``
    when either fallback is something else (``github.run_id``, a sha, a literal): that dispatch stays ambiguous.
    """
    block = _CONCURRENCY_BLOCK_RE.search(text)
    group = _GROUP_VALUE_RE.search(block.group(1)) if block else None
    run_name = _RUN_NAME_RE.search(text)
    name = _WORKFLOW_NAME_RE.search(text)
    if not (group and run_name and name) or not _ENDS_IN_REF_RE.search(group.group(1)):
        return None
    if not _ENDS_IN_WORKFLOW_RE.search(run_name.group(1)):
        return None
    return name.group(1).strip("\"'")


def per_commit_group_events(text: str) -> Optional[FrozenSet[str]]:
    """Events whose concurrency group is keyed on the commit, for one workflow's text; empty when none.

    ``${{ github.sha }}`` in the group makes every commit its own group, so two runs on different commits
    hold different groups and neither supersedes the other (coverage.yml keys every event on it; ci.yml did for a push
    until #23060 removed that trigger). A group that names the sha only for a push
    (``github.event_name == 'push' && github.sha``) is per-commit for ``push`` alone; any other use of the
    sha is per-commit for every event, returned as ``None``.
    """
    block = _CONCURRENCY_BLOCK_RE.search(text)
    group = _GROUP_VALUE_RE.search(block.group(1)) if block else None
    if group is None or "github.sha" not in group.group(1):
        return frozenset()
    return frozenset({"push"}) if _PUSH_ONLY_SHA_RE.search(group.group(1)) else None


class ConcurrencyPaths(set):
    """The workflows declaring a workflow-level ``concurrency:``, plus which of them key a group per commit.

    A ``set`` of paths, so every existing caller keeps working; ``per_commit`` maps a path to the events its
    group is commit-keyed for (``None`` = every event). Paths absent from it key on the ref (#22946).
    """

    per_commit: Dict[str, Optional[FrozenSet[str]]]
    run_specific: Dict[str, FrozenSet[str]]
    input_keyed: Dict[str, FrozenSet[str]]
    ref_fallback: Dict[str, str]

    def __init__(
        self,
        paths: Set[str],
        per_commit: Dict[str, Optional[FrozenSet[str]]],
        run_specific: Optional[Dict[str, FrozenSet[str]]] = None,
        input_keyed: Optional[Dict[str, FrozenSet[str]]] = None,
        ref_fallback: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(paths)
        self.per_commit = per_commit
        self.run_specific = run_specific or {}
        self.input_keyed = input_keyed or {}
        self.ref_fallback = ref_fallback or {}


def concurrency_workflow_paths(workflow_dir: str) -> Optional[Set[str]]:
    """Repo-relative paths of workflows declaring a workflow-level ``concurrency:``.

    Without one, two queued runs on a branch are both real work: neither holds a
    group, so neither supersedes the other (#18036). The result also records the
    workflows whose group is keyed per commit (:class:`ConcurrencyPaths`).
    """
    paths = workflow_paths_matching(workflow_dir, declares_workflow_concurrency)
    if paths is None:
        return None
    per_commit: Dict[str, Optional[FrozenSet[str]]] = {}
    run_specific: Dict[str, FrozenSet[str]] = {}
    input_keyed: Dict[str, FrozenSet[str]] = {}
    ref_fallback: Dict[str, str] = {}
    for path in paths:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            continue
        events = per_commit_group_events(text)
        if events is None or events:
            per_commit[path] = events
        if run_events := run_specific_group_events(text):
            run_specific[path] = run_events
        if input_events := input_keyed_group_events(text):
            input_keyed[path] = input_events
        if (title := ref_fallback_title(text)) is not None:
            ref_fallback[path] = title
    return ConcurrencyPaths(paths, per_commit, run_specific, input_keyed, ref_fallback)


def run_has_concurrency_group(run: Dict[str, Any], concurrency_paths: Optional[Set[str]]) -> bool:
    """False only when the run's workflow is known to declare no ``concurrency:``."""
    path = str(run.get("path") or "")
    return concurrency_paths is None or not path or path in concurrency_paths


def _pull_request_number(run: Dict[str, Any]) -> Optional[int]:
    for pull in run.get("pull_requests") or []:
        if pull.get("number"):
            return pull["number"]
    return None


def concurrency_group_key(
    run: Dict[str, Any],
    per_commit: Optional[Dict[str, Optional[FrozenSet[str]]]] = None,
    run_specific: Optional[Dict[str, FrozenSet[str]]] = None,
    input_keyed: Optional[Dict[str, FrozenSet[str]]] = None,
    ref_fallback: Optional[Dict[str, str]] = None,
) -> Tuple[Any, Any, Any]:
    """The identity a concurrency group actually has (#13439, #18036).

    The group expression is ``${{ github.workflow }}-${{ github.ref }}``. For a
    ``push`` run ``github.ref`` is ``refs/heads/<branch>``, so the key is
    ``(workflow_id, branch, event)``. For a ``pull_request`` run it is
    ``refs/pull/<n>/merge``: the key is ``(workflow_id, "refs/pull/<n>/merge",
    event)``, reconstructed from the run's pull-request number. Two different
    pull requests can share one head branch, and keying them on the branch would
    report the older one's ordinary queued run as a superseded predecessor. The
    same pull request re-pushed keeps its number, so its runs still group.

    A pull_request run with no pull-request number (the API omits it for some
    runs) falls back to the branch: nothing better is known.

    A workflow whose group names ``github.sha`` (*per_commit*, from
    :func:`concurrency_workflow_paths`) keys on the commit instead: runs on two
    commits hold two groups, so the older is not a predecessor of the newer (#22946). An event the group keys
    on ``github.run_id`` (*run_specific*) is its own group per run: it never has a predecessor.

    A dispatch whose group depends on ``inputs.*`` (*input_keyed*) is reconstructed from its run name when that
    names the group (``PR #<n> @ ..`` holds ``pr-<n>``; ``stack <ref> @ ..`` or ``stack <ref>: PRs ..`` has no pull
    request number and holds the ref group; a title equal to the *ref_fallback* name holds it too). Anything else is
    ambiguous and is its own group (#22946).
    """
    path = str(run.get("path") or "")
    if run_specific and run.get("event") in run_specific.get(path, ()):
        return (run.get("workflow_id"), f"run:{run.get('id')}", run.get("event"))
    if input_keyed and run.get("event") in input_keyed.get(path, ()):
        return _input_keyed_group(run, (ref_fallback or {}).get(path))
    if per_commit and path in per_commit:
        events = per_commit[path]
        if events is None or run.get("event") in events:
            return (run.get("workflow_id"), f"sha:{run.get('head_sha')}", run.get("event"))
    number = _pull_request_number(run)
    if run.get("event") in PULL_REQUEST_EVENTS and number is not None:
        return (run.get("workflow_id"), f"refs/pull/{number}/merge", run.get("event"))
    return (run.get("workflow_id"), run.get("head_branch"), run.get("event"))


def _input_keyed_group(run: Dict[str, Any], fallback_title: Optional[str]) -> Tuple[Any, Any, Any]:
    """The group of an ``inputs.*``-keyed dispatch, from its run name; its own group when that names none."""
    title = str(run.get("display_title") or "")
    pr = re.match(r"PR #(\d+) @ ", title)
    if pr:
        return (run.get("workflow_id"), f"pr-{pr.group(1)}", run.get("event"))
    if re.match(r"stack [^\s:]+(?: @ |: PRs )", title) or (fallback_title is not None and title == fallback_title):
        return (run.get("workflow_id"), run.get("head_branch"), run.get("event"))
    return (run.get("workflow_id"), f"run:{run.get('id')}", run.get("event"))


def _run_ordering_key(run: Dict[str, Any]) -> Tuple[Any, Any]:
    """Newest-last ordering: ``run_number`` first, ``created_at`` as tiebreak."""
    return (run.get("run_number") or 0, run.get("created_at") or "")


def _same_repo_concurrency_groups(
    runs: Sequence[Dict[str, Any]], repository: str, concurrency_paths: Optional[Set[str]]
) -> Dict[Tuple[Any, Any, Any], List[Dict[str, Any]]]:
    """Same-repo runs whose workflow holds a concurrency group, keyed by that group."""
    groups: Dict[Tuple[Any, Any, Any], List[Dict[str, Any]]] = {}
    for run in runs:
        if not run_is_same_repo(run, repository) or not run_has_concurrency_group(run, concurrency_paths):
            continue
        key = concurrency_group_key(
            run,
            getattr(concurrency_paths, "per_commit", None),
            getattr(concurrency_paths, "run_specific", None),
            getattr(concurrency_paths, "input_keyed", None),
            getattr(concurrency_paths, "ref_fallback", None),
        )
        groups.setdefault(key, []).append(run)
    return groups


def superseded_stuck_runs(
    runs: Sequence[Dict[str, Any]],
    now: datetime,
    repository: str,
    grace_minutes: int,
    budget: int,
    concurrency_paths: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Runs safe to force-cancel because a newer run holds their group (#13439).

    A run qualifies only when **all** hold:

    * it is **not the newest** in its group — the newest is never touched, under
      any condition, because it is the run everything else is waiting for;
    * its status is in :data:`STUCK_QUEUE_STATUSES` — ``in_progress`` means real
      work is happening, and ``waiting``/``requested`` are approval gates;
    * it is older than *grace_minutes* — a legitimate brief queue must not be
      mistaken for a stuck one;
    * its head repository is *repository* — the same fork restriction the
      approval sweep uses, and for the same reason: never act on a run built
      from contributor-supplied code;
    * its workflow declares a workflow-level ``concurrency:`` — see
      :func:`concurrency_workflow_paths`; ``None`` disables this filter.

    The result is truncated to *budget* oldest-first, so one sweep cannot cancel
    the world if the grouping logic is ever wrong.

    *runs* must be the LIVE population, not just the queued one — see
    :data:`SUPERSESSION_POPULATION_STATUSES` for why.
    """
    groups = _same_repo_concurrency_groups(runs, repository, concurrency_paths)
    stuck: List[Dict[str, Any]] = []
    for members in groups.values():
        if len(members) < 2:
            continue  # nothing supersedes it
        ordered = sorted(members, key=_run_ordering_key)
        for run in ordered[:-1]:  # every member except the newest
            if run.get("status") not in STUCK_QUEUE_STATUSES:
                continue
            waited = age_minutes(run.get("created_at"), now)
            if waited is None or waited < grace_minutes:
                continue
            stuck.append(run)

    stuck.sort(key=lambda r: r.get("created_at") or "")
    return stuck[:budget]


def collect_supersession_population(api: RunLister, queued: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every live run supersession can turn on, de-duplicated by run id.

    *queued* is the caller's existing ``status=queued`` page, reused rather than
    re-fetched. The remaining statuses in
    :data:`SUPERSESSION_POPULATION_STATUSES` are fetched here, one listing each.
    """
    by_id: Dict[Any, Dict[str, Any]] = {}
    for run in queued:
        by_id.setdefault(run.get("id"), run)
    for status in SUPERSESSION_POPULATION_STATUSES:
        if status == "queued":
            continue  # the caller already paid for this page
        for run in api.recent_runs(run_status=status):
            by_id.setdefault(run.get("id"), run)
    return list(by_id.values())


def superseded_run_line(run: Dict[str, Any], now: datetime, run_url: Callable[[Dict[str, Any]], str]) -> str:
    waited = age_minutes(run.get("created_at"), now)
    waited_text = f"{waited:.0f}m" if waited is not None else "unknown"
    return (
        f"  {run.get('name')} on {run.get('head_branch')} ({run.get('event')}) — "
        f"run #{run.get('run_number')}, {run.get('status')} {waited_text} "
        f"({run_url(run)})"
    )


def superseded_report_lines(
    superseded: Sequence[Dict[str, Any]],
    population_size: int,
    repository: str,
    now: datetime,
    grace_minutes: int,
    run_url: Callable[[Dict[str, Any]], str],
    reported_cap: int = DEFAULT_SUPERSEDED_REPORTED,
    skipped_known: int = 0,
) -> List[str]:
    """The human-readable report for a supersession scan, found or not found.

    The first line is emitted whether or not anything was found, and it names
    every selector that produced the number — statuses, grace window, fork
    restriction. A sweep that prints nothing when it finds nothing is
    indistinguishable from one that did not run
    (``docs/developer/MEASUREMENT_DISCIPLINE.md``).
    """
    selectors = (
        f"statuses {'/'.join(SUPERSESSION_POPULATION_STATUSES)}, "
        f"grace >={grace_minutes}m, heads in {repository} only, "
        f"group=(workflow, ref [PR number for pull_request], event), workflows with concurrency: only"
    )
    lines = [
        f"Supersession scan: {len(superseded)} stuck predecessor(s) "
        f"among {population_size} live run(s) [{selectors}]."
    ]
    if skipped_known:  # #23480: said on the first line, so a smaller count is never mistaken for a cleaner queue
        lines[0] += f" {skipped_known} more skipped as known-uncancellable (#23480)."
    if not superseded:
        return lines
    lines.append(
        f"::error::{len(superseded)} workflow run(s) are superseded predecessors still holding a "
        "concurrency group (#13439). Each is older than the grace window, is NOT the newest run in "
        "its group, and is queued/pending — so cancel-in-progress will never reap it and the newest "
        "run in its group cannot start."
    )
    for run in superseded[:reported_cap]:
        lines.append(superseded_run_line(run, now, run_url))
    if len(superseded) > reported_cap:
        lines.append(f"  ... and {len(superseded) - reported_cap} more (output capped at {reported_cap}).")
    lines.append(
        "  Clear each with: gh api -X POST "
        f"repos/{repository}/actions/runs/<run-id>/force-cancel — plain `cancel` does not clear "
        "this state. This watchdog reports rather than cancels; see ci_run_supersession.__doc__."
    )
    return lines
