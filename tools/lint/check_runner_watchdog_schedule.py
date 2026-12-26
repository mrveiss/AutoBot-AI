#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#15309 — a watchdog scheduled nowhere and a watchdog that ran and found
nothing are indistinguishable from the outside. Both self-hosted runners had
no watchdog: the only entry that scheduled ``scripts/runner-watchdog.sh`` was
an untracked cron line on a host that no longer ran a runner, and its log
redirect was unwritable there anyway — so the gap produced zero signal for
months.

This module cannot observe a live host (no CI job here can SSH to the runner
fleet, and even a self-hosted job checking itself proves nothing about the
*other* runner). What it CAN verify from the repo is the half that must stay
true for the host-side schedule to even be installable:

- ``scripts/runner-watchdog-inventory.yaml`` (the SSOT for which runners are
  expected to have the watchdog scheduled) lists at least one runner — a
  "reach floor" (see ``check_mcp_tool_permission_coverage.py`` for the same
  pattern): an inventory silently emptied by a bad edit must fail loudly, not
  read as "nothing to check".
- Every inventory entry has a non-empty ``name`` and ``service``, and the
  ``service`` matches GitHub's own runner-installer naming convention for
  that ``name`` (``actions.runner.<owner>-<repo>.<name>.service``) — the
  literal-drifted-from-reality shape that made fault #2 of #15309 possible.
- The systemd templates the inventory's own doc points operators at
  (``scripts/systemd/runner-watchdog@.service`` /
  ``.timer``) exist and are tracked, so "install the watchdog" has something
  concrete to install rather than a description of what someone should write.
- Every self-hosted label a workflow or composite action under ``.github/``
  routes to is declared by some inventory runner's ``labels`` (#23650): a route
  naming a retired host's label otherwise queues, or clamps to nothing, silently.
  Read as a label: every value of a literal ``runs-on`` that is not a
  GitHub-hosted image; every label quoted in a value position of a ``runs-on``
  expression (the bare literal and the operands of ``&&`` and ``||``; not a
  comparison operand, a function argument or an index) that is not a
  GitHub-hosted image; every item of a list, or of a bracketed JSON route in
  any string, that names ``self-hosted``; and, by the ``autobot-`` prefix every
  custom inventory label carries, a label quoted anywhere in a ``runs-on``
  expression, a value of a matrix key that ``runs-on`` reads (nested too:
  ``matrix.a.b`` or ``matrix['a']['b']``), and a runner input (a ``with:``
  value, or an input's ``default`` or ``options``, named ``runner`` or
  ``*_runner``). Not read: a label without that prefix as a function argument of
  a ``runs-on`` expression, in a matrix value or in a runner input; a scalar
  label a script computes; and a label that reaches ``runs-on`` through a
  repository variable or a matrix an expression builds. A ``runs-on`` that reads
  ``matrix`` whole (``toJSON(matrix)``, a comparison), or by a numeric or
  computed index or a ``*`` filter, cannot be resolved, so the audit fails and
  names the job.
- No inventory entry's ``verified`` date has gone stale past
  ``max_verified_age_days`` — the SSOT is only trustworthy if someone keeps
  re-confirming it against ``gh api repos/:owner/:repo/actions/runners``, and
  a doc nobody revisits is exactly how fault #2 happened the first time.

WHY A REQUIRED CHECK AND NOT ONLY A TEST. The direction of failure here is
the same as every other audit `code-quality.yml` runs with `--audit`: an
inventory entry silently deleted, or a `verified` date nobody bumps, makes
this scan find FEWER problems, not more — it goes greener by doing nothing.
`repo_tests/runner_watchdog_schedule_test.py` imports these functions rather
than restating the rule (same shape as `code_quality_guard_reach_test.py`).

What this module cannot do, and does not claim to: prove the watchdog is
actually running on a given host, or that today's inventory still matches
`gh api .../actions/runners`. Those are host-observable facts; the staleness
floor is the mechanism that forces a human back to that command periodically
rather than letting the check quietly cover for a fact GitHub already
contradicts.
"""

from __future__ import annotations

import argparse
import datetime
import logging
import pathlib
import re
import sys

import yaml

# #13842: sibling-directory insert, so this resolves whether the checker
# runs as a script (`python3 tools/lint/<name>.py`, which CI does) or is
# imported as a module. A `tools.lint.` path works only in the second
# case and fails the first with ModuleNotFoundError.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from _scan_helpers import configure_logging  # noqa: E402

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

logger = logging.getLogger(__name__)

#: Repo-relative path of this checker, quoted in the messages that ask for an edit.
SELF_REL = "tools/lint/check_runner_watchdog_schedule.py"

INVENTORY_PATH = _REPO_ROOT / "scripts" / "runner-watchdog-inventory.yaml"
SERVICE_TEMPLATE_PATH = _REPO_ROOT / "scripts" / "systemd" / "runner-watchdog@.service"
TIMER_TEMPLATE_PATH = _REPO_ROOT / "scripts" / "systemd" / "runner-watchdog@.timer"

#: At least one runner must be listed, or the whole audit asserts nothing
#: (#15309's own reach-floor requirement). Every registered runner is listed
#: (#23650), so 1 is a floor, not a target -- raise it if this should track
#: headcount.
INVENTORY_FLOOR = 1

GITHUB_DIR = _REPO_ROOT / ".github"

#: ``runs-on`` prefixes of GitHub-hosted images: out of scope for the label check.
_HOSTED_PREFIXES = ("ubuntu-", "windows-", "macos-")

#: One list item that is a label, optionally quoted.
_LABEL_RE = re.compile(r"""^["']?[A-Za-z0-9_.-]+["']?$""")

#: A flow list naming ``self-hosted`` inside a string: ``fromJSON('[...]')`` or a JSON route built by a script.
_ROUTE_LIST_RE = re.compile(r"\[([^\[\]]*\bself-hosted\b[^\[\]]*)\]")

#: The prefix every custom label in the inventory carries (``autobot-heavy``, ``autobot-light``). Outside a literal
#: ``runs-on`` a label sits among event names, comparison operands and paths, so only a value with this prefix is
#: read as one there. repo_tests/runner_watchdog_schedule_test.py fails when a custom inventory label lacks it.
CUSTOM_LABEL_PREFIX = "autobot-"

#: A custom label quoted inside a string: ``'autobot-x'`` in an expression, or the JSON ``"autobot-x"``.
_QUOTED_CUSTOM_RE = re.compile(rf"""["']({re.escape(CUSTOM_LABEL_PREFIX)}[A-Za-z0-9_.-]+)["']""")

#: A matrix key, and a ``matrix`` reference in a ``runs-on``: one or more ``.key`` or ``['key']`` segments.
#: GitHub expressions read context and property names case-insensitively, so both reference patterns do too.
_MATRIX_KEY = r"[A-Za-z_][A-Za-z0-9_-]*"
_MATRIX_KEY_RE = re.compile(_MATRIX_KEY)
_MATRIX_REF_RE = re.compile(rf"\bmatrix((?:\.{_MATRIX_KEY}|\[\s*'{_MATRIX_KEY}'\s*\])+)", re.IGNORECASE)

#: ``matrix`` still followed by an index or property once every ``_MATRIX_REF_RE`` reference is collapsed to
#: ``matrix``: a numeric or computed index, or a ``*`` filter, which the label scan cannot resolve.
_UNREAD_MATRIX_RE = re.compile(r"(?<![.\w-])matrix\s*[\[.]", re.IGNORECASE)

#: A ``${{ }}`` expression body (a ``}}`` inside a quoted string does not end it), a quoted string literal, and
#: ``matrix`` with no index or property after it: the whole context, passed to a function or compared.
_EXPRESSION_RE = re.compile(r"\$\{\{((?:'[^']*'|[^'}]|\}(?!\}))*)\}\}")
_LITERAL_RE = re.compile(r"'[^']*'")
_BARE_MATRIX_RE = re.compile(r"(?<![.\w-])matrix(?![\w-])(?!\s*[\[.])", re.IGNORECASE)

#: One token of an expression: a string literal (``''`` escapes a quote), a name, a comparison or any other sign.
_TOKEN_RE = re.compile(r"'(?:[^']|'')*'|[A-Za-z_][A-Za-z0-9_-]*|==|!=|<=|>=|\S")
_COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})
_NAME_START_RE = re.compile(r"[A-Za-z_]")

#: An input that carries a runner: ``runner``, or a name ending ``_runner`` or ``-runner``.
_RUNNER_INPUT_RE = re.compile(r"^(?:.*[_-])?runner$", re.IGNORECASE)

#: Read by check_code_quality_guard_reach.py --audit (registered in
#: _GUARDED_CHECKERS there). This checker's real inputs are all UNDER
#: tools/lint/** or repo_tests/** except the inventory itself and the
#: systemd templates it verifies exist -- those three are the ones that
#: need their own filter entry, or a PR touching only one of them would
#: skip code-quality and this audit would never re-run on the exact
#: change it exists to catch (#14550/#14551's shape).
GUARD_INPUT_PATHS = (
    "scripts/runner-watchdog-inventory.yaml",
    ".github/workflows/**",
    ".github/actions/**",
    "scripts/systemd/runner-watchdog@.service",
    "scripts/systemd/runner-watchdog@.timer",
)

#: actions.runner.<owner>-<repo-with-dashes>.<runner-name>.service -- the
#: naming convention GitHub's own runner installer uses, and the one
#: scripts/systemd/runner-watchdog@.service assumes when it derives
#: SERVICE_NAME from the instance name.
_SERVICE_NAME_RE = re.compile(r"^actions\.runner\.[A-Za-z0-9]+-[A-Za-z0-9-]+\.(?P<runner>[^.]+)\.service$")


def _rel(path: pathlib.Path) -> str:
    """repo-relative for messages when possible; falls back to the raw path
    for fixtures (tests) that legitimately live outside the repo tree."""
    try:
        return str(path.relative_to(_REPO_ROOT))
    except ValueError:
        return str(path)


def load_inventory(path: pathlib.Path = INVENTORY_PATH) -> dict:
    """Parse the inventory YAML. Raises on missing/unparseable file -- a
    missing SSOT is not "zero runners to check", it is a broken check."""
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path} did not parse to a mapping")
    return data


def _check_templates(service_template: pathlib.Path, timer_template: pathlib.Path) -> list[str]:
    """Both systemd templates must exist -- an inventory entry is an
    instruction to install THESE files; missing either leaves "schedule the
    watchdog" with nothing concrete to run (#15309)."""
    problems: list[str] = []
    if not service_template.is_file():
        problems.append(
            f"{_rel(service_template)} is missing. The inventory tells an "
            "operator which runners need the watchdog scheduled; this template is what they "
            "install. Without it, 'schedule the watchdog' has nothing concrete to run (#15309)."
        )
    if not timer_template.is_file():
        problems.append(f"{_rel(timer_template)} is missing (see above; same requirement).")
    return problems


def _check_service_name(idx: int, name: str, service: object) -> list[str]:
    """The service string must both be a valid unit name AND name the SAME
    runner as its own entry -- the exact literal-drifted-from-reality shape
    that let #15309 fault #2 target a decommissioned runner unnoticed."""
    if not service or not isinstance(service, str):
        return [f"runners[{idx}] ('{name}'): missing or empty 'service'."]

    match = _SERVICE_NAME_RE.match(service)
    if not match:
        return [
            f"runners[{idx}] ('{name}'): service '{service}' does not match "
            "actions.runner.<owner>-<repo>.<runner-name>.service."
        ]
    if match.group("runner") != name:
        return [
            f"runners[{idx}]: service names runner '{match.group('runner')}' but the "
            f"entry's own name is '{name}' -- this is exactly the literal-drifted-from-"
            "reality shape that let #15309 fault #2 target a decommissioned runner unnoticed."
        ]
    return []


def _check_verified_date(
    idx: int, name: str, verified: object, max_age_days: int | None, today: datetime.date
) -> list[str]:
    """`verified` must be a real ISO date within `max_age_days` of today --
    the mechanism that forces periodic re-confirmation against `gh api
    .../actions/runners` rather than trusting a doc nobody revisits."""
    if not verified or not isinstance(verified, str):
        return [f"runners[{idx}] ('{name}'): missing or empty 'verified' date."]

    try:
        verified_date = datetime.date.fromisoformat(verified)
    except ValueError:
        return [f"runners[{idx}] ('{name}'): 'verified' is not an ISO date: '{verified}'."]

    if max_age_days is None:
        return []
    age = (today - verified_date).days
    if age <= max_age_days:
        return []
    return [
        f"runners[{idx}] ('{name}'): 'verified' is {age} days old, past the "
        f"{max_age_days}-day floor. Re-confirm against `gh api "
        "repos/:owner/:repo/actions/runners` and bump the date, or this entry "
        "may be describing a runner that no longer exists (#15309)."
    ]


def _check_entry(
    idx: int, entry: object, seen_names: set[str], max_age_days: int | None, today: datetime.date
) -> tuple[str | None, list[str]]:
    """Validate one inventory entry. Returns (name if counted, problems)."""
    if not isinstance(entry, dict):
        return None, [f"runners[{idx}] is not a mapping: {entry!r}"]

    name = entry.get("name")
    if not name or not isinstance(name, str):
        return None, [f"runners[{idx}]: missing or empty 'name'."]

    problems: list[str] = []
    if name in seen_names:
        problems.append(f"runners: duplicate entry for '{name}'.")

    problems.extend(_check_service_name(idx, name, entry.get("service")))
    problems.extend(_check_verified_date(idx, name, entry.get("verified"), max_age_days, today))
    return name, problems


def audit(
    inventory_path: pathlib.Path = INVENTORY_PATH,
    service_template: pathlib.Path = SERVICE_TEMPLATE_PATH,
    timer_template: pathlib.Path = TIMER_TEMPLATE_PATH,
    today: datetime.date | None = None,
) -> tuple[int, list[str]]:
    """Returns (runners reached, problems). Empty problems == pass."""
    problems = _check_templates(service_template, timer_template)
    today = today or datetime.date.today()

    try:
        data = load_inventory(inventory_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        problems.append(f"could not load {_rel(inventory_path)}: {exc}")
        return 0, problems

    runners = data.get("runners")
    if not isinstance(runners, list):
        problems.append(f"{_rel(inventory_path)}: 'runners' is missing or not a list.")
        return 0, problems

    max_age_days = data.get("max_verified_age_days")
    if not isinstance(max_age_days, int) or max_age_days <= 0:
        problems.append(
            f"{_rel(inventory_path)}: 'max_verified_age_days' must be a positive "
            "integer -- it is what forces periodic re-confirmation against "
            "`gh api repos/:owner/:repo/actions/runners` (#15309)."
        )
        max_age_days = None

    seen_names: set[str] = set()
    reached = 0
    for idx, entry in enumerate(runners):
        name, entry_problems = _check_entry(idx, entry, seen_names, max_age_days, today)
        problems.extend(entry_problems)
        if name:
            reached += 1
            seen_names.add(name)

    if reached < INVENTORY_FLOOR:
        problems.append(
            f"only {reached} runner(s) reached the inventory, below the floor of {INVENTORY_FLOOR}. "
            f"A scan of an emptied {_rel(inventory_path)} would otherwise pass "
            "having asserted nothing (#15309)."
        )

    return reached, problems


def _labels_in(node: object) -> set[str]:
    """Self-hosted labels named anywhere under a parsed workflow node."""
    found: set[str] = set()
    if isinstance(node, dict):
        found |= _runs_on_labels(node.get("runs-on")) | _matrix_labels(node) | _runner_input_labels(node)
        for value in node.values():
            found |= _labels_in(value)
    elif isinstance(node, list):
        if "self-hosted" in node:  # an expression item is not a label itself; _custom_labels reads inside it
            found |= {str(item) for item in node if "${{" not in str(item)}
        for item in node:
            found |= _labels_in(item)
    elif isinstance(node, str):
        for body in _ROUTE_LIST_RE.findall(node.replace('\\"', '"')):
            parts = [part.strip() for part in body.split(",") if part.strip()]
            if all(_LABEL_RE.match(part) for part in parts):  # not a shell `[ "$x" = "self-hosted" ]` test
                found |= {part.strip("\"'") for part in parts}
    return found


def _custom_labels(value: object) -> set[str]:
    """``autobot-*`` labels in a routing value: a plain YAML value is read whole, and a quoted literal inside a
    string (an expression or a JSON route) is read on its own. Lists are read item by item."""
    if isinstance(value, list):
        return {label for item in value for label in _custom_labels(item)}
    if not isinstance(value, str):
        return set()
    if value.startswith(CUSTOM_LABEL_PREFIX) and _LABEL_RE.match(value):
        return {value.strip("\"'")}
    return set(_QUOTED_CUSTOM_RE.findall(value))


def _value_literals(body: str) -> list[str]:
    """The string literals of one expression body that can become its value: not a comparison operand, bare or
    inside a parenthesised operand, and not inside a function call's parentheses or an index. Other grouping
    parentheses keep their literals."""
    tokens = ["", *_TOKEN_RE.findall(body), ""]
    groups: list[tuple[bool, int]] = []  # per open bracket: (literals unread, len(found) when it opened)
    found: list[str] = []
    for before, token, after in zip(tokens, tokens[1:], tokens[2:]):
        if token in ("(", "["):
            unread = token == "[" or before in _COMPARISONS or bool(_NAME_START_RE.match(before))
            groups.append((unread, len(found)))
        elif token in (")", "]"):
            start = groups.pop()[1] if groups else len(found)
            if after in _COMPARISONS:  # the group just closed is the left operand: drop what it collected
                del found[start:]
        elif len(token) > 1 and token.startswith("'") and not any(unread for unread, _ in groups):
            if before not in _COMPARISONS and after not in _COMPARISONS:
                found.append(token[1:-1])
    return found


def _expression_labels(values: list[object]) -> set[str]:
    """Self-hosted labels quoted in a value position of the ``runs-on`` expressions among ``values``."""
    bodies = [body for v in values if isinstance(v, str) for body in _EXPRESSION_RE.findall(v)]
    literals = [literal for body in bodies for literal in _value_literals(body)]
    return {v.strip('"') for v in literals if _LABEL_RE.match(v) and not v.startswith(_HOSTED_PREFIXES)}


def _runs_on_labels(runs_on: object) -> set[str]:
    """Labels of a ``runs-on``: every literal value that is not GitHub-hosted, every such label quoted in a value
    position of an expression (``cond && 'my-host' || 'ubuntu-latest'``), and every ``autobot-*`` label quoted
    anywhere in one (``fromJSON('"autobot-x"')``)."""
    if isinstance(runs_on, dict):
        runs_on = runs_on.get("labels")
    values = runs_on if isinstance(runs_on, list) else [runs_on]
    literal = {v for v in values if isinstance(v, str) and "${{" not in v and not v.startswith(_HOSTED_PREFIXES)}
    return literal | _expression_labels(values) | _custom_labels(values)


def _strings(node: object) -> list[str]:
    """Every string value under a ``runs-on``, unescaped, whether it is a scalar, a list or a mapping."""
    if isinstance(node, str):
        return [node]
    items = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
    return [text for item in items for text in _strings(item)]


def _matrix_values(node: object, path: list[str]) -> list[object]:
    """Values at ``path`` under a matrix node; a list on the way is read item by item, and a mapping at the end
    of the path is a ``runs-on`` object, read by its ``labels``. A string met before the end of the path is an
    expression that builds the rest, so it is returned for its quoted labels. Keys match case-insensitively."""
    if isinstance(node, list):
        return [value for item in node for value in _matrix_values(item, path)]
    if not path:
        return [node.get("labels") if isinstance(node, dict) else node]
    if isinstance(node, dict):
        hits = [value for key, value in node.items() if str(key).lower() == path[0].lower()]
        return [found for hit in hits for found in _matrix_values(hit, path[1:])]
    return [node] if isinstance(node, str) else []


def _matrix_labels(job: dict) -> set[str]:
    """``autobot-*`` labels among the ``strategy.matrix`` values the job's ``runs-on`` reads as ``matrix.<key>``,
    nested keys included, in the matrix itself and in its ``include`` rows. A matrix built by an expression is
    not read."""
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict):
        return set()
    include = matrix.get("include")
    rows = [matrix, *(row for row in include if isinstance(row, dict))] if isinstance(include, list) else [matrix]
    refs = [ref for text in _strings(job.get("runs-on")) for ref in _MATRIX_REF_RE.findall(text)]
    paths = [_MATRIX_KEY_RE.findall(ref) for ref in refs]
    return _custom_labels([value for row in rows for path in paths for value in _matrix_values(row, path)])


def _runner_input_labels(node: dict) -> set[str]:
    """``autobot-*`` labels passed to (``with:``) or offered by (``inputs:`` default and options) an input that
    carries a runner, such as a reusable workflow's ``runner`` read by ``runs-on: ${{ fromJSON(inputs.runner) }}``."""
    values: list[object] = []
    for block in (node.get("with"), node.get("inputs")):
        for name, value in block.items() if isinstance(block, dict) else ():
            if isinstance(name, str) and _RUNNER_INPUT_RE.match(name):
                values += [value.get("default"), value.get("options")] if isinstance(value, dict) else [value]
    return _custom_labels(values)


def routed_labels(github_dir: pathlib.Path = GITHUB_DIR) -> dict[str, list[str]]:
    """``{label: files routing to it}`` over every workflow and composite action."""
    files = [*github_dir.glob("workflows/*.y*ml"), *github_dir.glob("actions/**/action.y*ml")]
    routed: dict[str, list[str]] = {}
    for path in sorted(files):
        for label in _labels_in(yaml.safe_load(path.read_text(encoding="utf-8"))):
            routed.setdefault(label, []).append(_rel(path))
    return routed


def _reads_unresolved_matrix(text: str) -> bool:
    """Whether a ``runs-on`` string reads ``matrix`` in a form the label scan cannot resolve."""
    if _UNREAD_MATRIX_RE.search(_MATRIX_REF_RE.sub("matrix", text)):
        return True
    return any(_BARE_MATRIX_RE.search(_LITERAL_RE.sub("''", body)) for body in _EXPRESSION_RE.findall(text))


def _unread_matrix_routes(github_dir: pathlib.Path) -> list[str]:
    """One problem per workflow job whose ``runs-on`` reads ``matrix`` in a form the label scan cannot resolve."""
    problems: list[str] = []
    for path in sorted(github_dir.glob("workflows/*.y*ml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        jobs = data.get("jobs") if isinstance(data, dict) else None
        for job_id, job in jobs.items() if isinstance(jobs, dict) else ():
            texts = _strings(job.get("runs-on")) if isinstance(job, dict) else []
            if any(_reads_unresolved_matrix(text) for text in texts):
                problems.append(
                    f"{_rel(path)}: job '{job_id}' reads matrix in runs-on whole, by a numeric or computed index "
                    "or by a '*' filter, so its labels cannot be checked: use matrix.<key> or matrix['<key>'] (#23650)."
                )
    return problems


def audit_routes(
    inventory_path: pathlib.Path = INVENTORY_PATH, github_dir: pathlib.Path = GITHUB_DIR
) -> tuple[int, list[str]]:
    """Returns (distinct labels routed to, problems) for labels no inventory runner declares, and for matrix
    references the scan cannot resolve (#23650)."""
    try:
        runners = load_inventory(inventory_path).get("runners") or []
        routed = routed_labels(github_dir)
        unread = _unread_matrix_routes(github_dir)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return 0, [f"could not check routed runner labels: {exc}"]
    if not routed:
        return 0, [*unread, f"no self-hosted route found under {_rel(github_dir)}: the label check asserted nothing."]
    declared = {str(label).lower() for r in runners if isinstance(r, dict) for label in (r.get("labels") or [])}
    return len(routed), unread + [
        f"label '{label}' is routed to by {', '.join(files)} but no runner in {_rel(inventory_path)} "
        "declares it: register the runner and list it, or remove the route (#23650)."
        for label, files in sorted(routed.items())
        if label.lower() not in declared
    ]


def main(argv: list[str]) -> int:
    configure_logging(logger)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--audit",
        action="store_true",
        help="verify the runner-watchdog inventory and its systemd templates",
    )
    args = parser.parse_args(argv)

    if not args.audit:
        parser.error("nothing to do — pass --audit")

    reached, problems = audit()
    labels, route_problems = audit_routes()
    problems += route_problems
    scope = f"{reached} runner(s) in the watchdog inventory and {labels} routed label(s)"

    if problems:
        logger.error("%s", "\n\n".join(problems))
        logger.error("\nRunner watchdog schedule audit FAILED over %s (#15309).", scope)
        return 1
    logger.info("Runner watchdog schedule audit clean over %s (#15309).", scope)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
