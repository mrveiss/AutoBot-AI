#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Turn a security scanner's report into a job verdict and a job summary (#13543).

Every scanner in `.github/workflows/security.yml` ended in `|| true`, so
`Dependency Security Scan` and `Static Application Security Testing (SAST)` could
go red only on checkout, toolchain setup or dependency install. A green tick said
nothing at all about security, while the job names claimed a substantive control.

This script is the missing half. It reads what a scanner wrote and decides:

* a report that is absent or unparseable is a HARD FAILURE, never zero findings.
  A scanner that died before writing its output is precisely the case that must
  not read as clean — the same rule `marker_suite_report.py` follows (#14930);
* findings at or above ``--fail-on`` fail the step, unless the exact finding is named
  by ``--allow-id`` — and an allowance that names a finding the scanner no longer
  reports is itself a failure, so the list cannot rot into a blanket;
* every run writes a severity table to ``$GITHUB_STEP_SUMMARY``, so the counts
  are readable from the checks tab without downloading an artifact.

``--fail-on never`` exists for a scanner whose backlog is too large to gate on
today. It is deliberately loud: the summary says in words that the step does not
gate, so nobody reads its green as a verdict. Silence there is how a name comes
to overclaim.
"""

# NOTE: deliberately NO ``from __future__ import annotations`` here, for the same
# reason marker_suite_report.py documents. ``@dataclass`` resolves *string*
# annotations by looking its own module up in ``sys.modules``; a module executed
# WITHOUT a ``sys.modules`` entry — which is how this directory's guard tests load
# their subject, to avoid tripping the sys.modules leak guard (#13337) — then dies
# at class-creation time with ``AttributeError: 'NoneType' object has no
# attribute '__dict__'``. Real annotations cost nothing and keep it loadable.

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import pip_audit_osv  # noqa: E402

from autobot_shared.report_error import ReportError  # noqa: E402
from autobot_shared.status_enums import Severity  # noqa: E402

# Most severe first. "unknown" is last and is still a finding: a scanner that
# reports no severity (pip-audit, flake8) must not be gated into invisibility.
SEVERITIES = tuple(s.value for s in (Severity.CRITICAL, *reversed(Severity.triage_ladder()), Severity.UNKNOWN))

_FLAKE8_LINE = re.compile(r"^(?P<location>[^:]+:\d+:\d+):\s+(?P<code>[A-Z]+\d+)\s")


@dataclass(frozen=True)
class Finding:
    severity: str
    identifier: str
    location: str
    #: Other names the scanner gives the same advisory. An advisory database can
    #: re-key an advisory (CVE -> PYSEC) with no new vulnerability behind it, so an
    #: allowance has to match any of its names, not only the current primary one (#16222).
    aliases: tuple[str, ...] = ()
    skip_reason: str = ""
    package_key: tuple[str, str] | None = None  # (normalised name, version or "")


def _normalise(raw: str) -> str:
    value = (raw or "").strip().lower()
    return value if value in SEVERITIES else "unknown"


def parse_bandit(payload: str) -> list[Finding]:
    """bandit ``-f json``: ``results[]`` with ``issue_severity`` HIGH/MEDIUM/LOW.

    A document without ``results`` is an ERROR, not a clean scan (#16185). Same
    shape as the npm defect: bandit emits well-formed JSON when it fails, and
    ``.get("results", [])`` turned that into zero findings and a PASS.
    """
    document = json.loads(payload)
    if not isinstance(document, dict) or "results" not in document:
        raise ReportError(
            "bandit produced no `results` key"
            + (f" ({document.get('errors') or 'unrecognised document'})" if isinstance(document, dict) else "")
            + ". A scan that did not run is not a scan that found nothing."
        )
    # A PARSE FAILURE KEEPS `results` AND FILLS `errors` (#16185). The check above
    # only catches a document with no `results` at all; real bandit output for a file
    # it could not parse is `{"results": [], "errors": [...]}` -- `results` present,
    # empty, and byte-identical in outcome to a genuinely clean scan. Measured: that
    # payload returned 0 findings and the gate PASSED. Every file bandit choked on was
    # reported as having nothing wrong with it.
    scan_errors = document.get("errors") or []
    if scan_errors:
        raise ReportError(
            f"bandit reported {len(scan_errors)} scan error(s), so its `results` cover "
            f"fewer files than were submitted: {scan_errors}. "
            "A file that was never parsed is not a file without findings."
        )
    return [
        Finding(
            severity=_normalise(result.get("issue_severity", "")),
            identifier=str(result.get("test_id", "?")),
            location=f"{result.get('filename', '?')}:{result.get('line_number', '?')}",
        )
        for result in document.get("results", [])
    ]


def parse_pip_audit(payload: str) -> list[Finding]:
    """pip-audit ``--format=json``: one finding per vuln, severity not reported.

    pip-audit carries no severity field, so every finding lands in ``unknown``.
    That is why the workflow gates it with ``--fail-on any``: filtering by a
    severity the tool never emits would silently pass everything.
    """
    return _pip_findings(_pip_dependencies(payload))


def _pip_dependencies(payload: str) -> list[dict]:
    document = json.loads(payload)
    # A MAPPING with no `dependencies` is an error document, not an empty scan
    # (#16185). The bare-list form is pip-audit's real alternative shape and stays
    # valid. This matters more here than anywhere else in this module: the gate
    # runs pip-audit at `--fail-on any` precisely because the tool emits no
    # severity, and a FAILED scan cleared that gate at every setting.
    if isinstance(document, dict) and "dependencies" not in document:
        raise ReportError(
            f"pip-audit produced no `dependencies` key ({document.get('error') or 'unrecognised document'}). "
            "A scan that did not run is not a scan that found nothing -- and this gate runs at "
            "--fail-on any, so a silent pass here means nothing was checked at all."
        )
    # PRE-EXISTING BUG, found by testing the branch this line claims to support:
    # `document.get(...)` is called on `document`, so a BARE LIST -- the alternative
    # shape the default is written for -- raised AttributeError instead of being
    # used. The fallback lived inside the call it was meant to protect, so the list
    # form has never worked.
    return document if isinstance(document, list) else document.get("dependencies", [])


def _pip_findings(dependencies: list[dict]) -> list[Finding]:
    """Count both reported vulnerabilities and gaps in audit coverage (#23596)."""
    findings = []
    for dependency in dependencies:
        location = dependency.get("name") or "?"
        if dependency.get("version"):
            location += f"=={dependency['version']}"
        if "skip_reason" in dependency:
            reason = str(dependency["skip_reason"] or "No reason supplied")
            findings.append(
                Finding(
                    "unknown",
                    "pip-audit-skip",
                    location,
                    skip_reason=reason,
                    package_key=pip_audit_osv.skip_key(dependency),
                )
            )
        vulns = dependency.get("vulns", [] if "skip_reason" in dependency else None)  # resolved rows need a list
        if not isinstance(vulns, list):
            raise ReportError(f"pip-audit row {location} has a non-list `vulns` ({type(vulns).__name__})")
        for vuln in vulns:
            aliases = tuple(str(alias) for alias in vuln.get("aliases") or ())
            findings.append(Finding("unknown", str(vuln.get("id", "?")), location, aliases))
    return findings


def _apply_osv(findings: list[Finding], path: Path, installed_path: Path | None) -> tuple[list[Finding], list[str]]:
    """Clear a skip only on a clean OSV row for the same package and version (#23596).

    An error document or unreadable report fails the gate."""
    installed = pip_audit_osv.load_installed(installed_path) if installed_path else {}
    try:
        rows = _pip_dependencies(path.read_text(encoding="utf-8"))
        if not all(isinstance(d, dict) for d in rows):
            raise TypeError("a row is not an object")
        return _reconcile_osv(findings, rows, installed)
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        raise ReportError(f"{path} is not readable as an OSV pip-audit report: {exc}") from exc


def _reconcile_osv(
    findings: list[Finding], dependencies: list[dict], installed: dict[str, str]
) -> tuple[list[Finding], list[str]]:
    findings = [pip_audit_osv.with_installed_version(f, installed) for f in findings]
    skipped = {f.package_key for f in findings if f.skip_reason and pip_audit_osv.is_installed(f.package_key, installed)}
    clean, flagged = pip_audit_osv.clean_keys(skipped, dependencies, installed)
    seen, additional = set(findings), []
    for row in flagged:  # an advisory already in the primary report is counted once
        new = [f for f in _pip_findings([row]) if not f.skip_reason and f not in seen]
        seen.update(new)
        additional.extend(new)
    drop = [f for f in findings if f.skip_reason and f.package_key in clean]
    return [f for f in findings if f not in drop] + additional, [f.location for f in drop]


def parse_npm_audit(payload: str) -> list[Finding]:
    """npm ``audit --json`` (npm 7+): the ``vulnerabilities`` map, one per package.

    A DOCUMENT WITHOUT THAT MAP IS AN ERROR, NOT A CLEAN RESULT (#16131 review).
    ``npm audit`` emits valid JSON on failure -- ``{"error": {"code": "ENOLOCK"}}``
    for a corrupt lockfile, ``{"message": "...ECONNREFUSED...", "error": {...}}``
    for an unreachable registry. Neither carries ``vulnerabilities``, so reading
    it with ``.get("vulnerabilities") or {}`` returned an empty list and the gate
    reported **PASS - 0 findings**.

    That is this module's own docstring being contradicted four lines down: it
    says an absent or unparseable report is a hard failure, and this made a
    *failed scan* indistinguishable from a *clean scan*. It applies to the
    blocking frontend gate too, not only the reporting ones -- a transient
    registry error there passed silently on a step whose header says security
    checks are blocking.
    """
    document = json.loads(payload)
    if not isinstance(document, dict) or "vulnerabilities" not in document:
        detail = ""
        if isinstance(document, dict):
            error = document.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            detail = f" (npm reported {code or document.get('message') or 'no vulnerabilities key'})"
        raise ReportError(
            "npm audit produced no `vulnerabilities` map" + detail + ". A scan that did not "
            "run is not a scan that found nothing -- fix the audit, do not read this as clean."
        )
    vulnerabilities = document.get("vulnerabilities") or {}
    advisory_ids = _npm_advisory_closure(vulnerabilities)
    findings: list[Finding] = []
    for name, entry in vulnerabilities.items():
        severity = _normalise(entry.get("severity", ""))
        location = str(entry.get("range", "?"))
        direct = _npm_direct_advisories(entry)
        if direct:
            # ONE FINDING PER ADVISORY. A package can carry several: npm puts
            # each in its own `via` object. Emitting one finding per PACKAGE
            # with the union of their ids let a single recorded allowance
            # excuse the package while a second, UNRECORDED high-severity
            # advisory on it went unjudged -- `not_allowed` accepts a finding
            # when ANY alias matches, so the blocking gate would have returned
            # success with a real finding unaddressed (CodeRabbit, review of
            # this PR). Split, so each advisory is judged on its own record.
            for ids in direct:
                findings.append(Finding(severity=severity, identifier=str(name), location=location, aliases=ids))
            continue
        # Purely transitive: no advisory of its own, so it exists only because
        # of its roots and inherits their ids. Safe because an unexcused root
        # still appears as its own finding and still fails.
        findings.append(
            Finding(severity=severity, identifier=str(name), location=location, aliases=advisory_ids[str(name)])
        )
    return findings


def _npm_direct_advisories(entry: dict) -> "list[tuple[str, ...]]":
    """Ids for each advisory this entry names DIRECTLY, one tuple per advisory.

    Grouped per advisory rather than unioned, so two advisories on one package
    stay independently judgeable. A `via` entry that is a package-name string
    is a transitive link, not an advisory, and is excluded here.
    """
    grouped = []
    for via in entry.get("via") or ():
        if not isinstance(via, dict):
            continue
        ids = set()
        url = str(via.get("url") or "")
        marker = url.rstrip("/").rsplit("/", 1)[-1]
        if marker.startswith("GHSA-"):
            ids.add(marker)
        source = via.get("source")
        if source is not None:
            ids.add(f"npm:{source}")
        grouped.append(tuple(sorted(ids)))
    return grouped


def _npm_advisory_closure(vulnerabilities: dict) -> "dict[str, tuple[str, ...]]":
    """Advisory ids per package, propagated along npm's `via` chains.

    npm keys `vulnerabilities` by PACKAGE and puts the advisory one level down
    in `via[].url`, but only on the package the advisory is actually against.
    A transitive dependent carries `via` as a list of package-name STRINGS, so
    it has no id of its own. One root advisory therefore surfaces as N findings
    of which only one can be matched by an advisory-id allowance -- the other
    N-1 fail with nothing able to excuse them.

    GHSA-vfj7-8cjw-p6xm (retired, no longer reported as of 2026-10-23) was the example: `braces` named it, while
    `micromatch`, `fast-glob`, `globby`, `stylelint` and
    `@vue/eslint-config-typescript` only name each other.

    Inheritance is sound because an UNEXCUSED root still appears as its own
    finding and still fails the gate. Excusing a dependent can therefore never
    hide a real problem -- it can only stop one decision being demanded six
    times. A package carrying its own advisory keeps that id too, so it is
    never excused by a neighbour's alone.
    """
    direct = {str(name): set(_npm_advisory_ids(entry)) for name, entry in vulnerabilities.items()}
    resolved = {name: set(ids) for name, ids in direct.items()}

    # ONLY purely-transitive entries inherit. A package naming an advisory of
    # its own is judged on that advisory, or an excused neighbour would launder
    # it: matching is "any recorded name wins", so a single inherited id would
    # excuse a package that also carries an unexcused one. A test asserts this
    # precisely because the first version of this function got it wrong.
    for _ in range(len(vulnerabilities) + 1):
        changed = False
        for name, entry in vulnerabilities.items():
            key = str(name)
            if direct[key]:
                continue
            for via in entry.get("via") or ():
                if isinstance(via, str) and via in resolved:
                    gained = resolved[via] - resolved[key]
                    if gained:
                        resolved[key] |= gained
                        changed = True
        if not changed:
            break
    return {name: tuple(sorted(ids)) for name, ids in resolved.items()}


def _npm_advisory_ids(entry: dict) -> tuple[str, ...]:
    """Every GHSA id behind one npm-audit entry, for allowance matching (#16222).

    npm keys `vulnerabilities` by PACKAGE, so a finding's identifier is `braces`
    and the advisory id lives one level down in `via[].url`. Without this, an
    allowance recorded by advisory id could never match an npm finding, and one
    root advisory appears as N package findings that nothing can excuse
    together: GHSA-vfj7-8cjw-p6xm (retired 2026-10-23) surfaced as `braces`, `micromatch`,
    `fast-glob`, `globby`, `stylelint` and `@vue/eslint-config-typescript`.

    Transitive entries carry `via` as a list of package-name STRINGS rather than
    advisory objects, so the id is resolved from the whole document by the
    caller's union below -- here we take what this entry itself names.
    """
    ids = set()
    for via in entry.get("via") or ():
        if isinstance(via, dict):
            url = str(via.get("url") or "")
            marker = url.rstrip("/").rsplit("/", 1)[-1]
            if marker.startswith("GHSA-"):
                ids.add(marker)
            source = via.get("source")
            if source is not None:
                ids.add(f"npm:{source}")
    return tuple(sorted(ids))


def parse_flake8(payload: str) -> list[Finding]:
    """flake8 default text output: ``path:line:col: CODE message``."""
    findings = []
    for line in payload.splitlines():
        match = _FLAKE8_LINE.match(line.strip())
        if match:
            findings.append(Finding(severity="unknown", identifier=match["code"], location=match["location"]))
    return findings


PARSERS = {
    "bandit": parse_bandit,
    "pip-audit": parse_pip_audit,
    "npm-audit": parse_npm_audit,
    "flake8": parse_flake8,
}


def read_report(path: Path, fmt: str) -> list[Finding]:
    """Parse one report, raising rather than returning an empty list."""
    if not path.exists():
        raise ReportError(
            f"expected {fmt} report {path} does not exist — the scanner did not reach the end of "
            f"its run. That is a failure, not an absence of findings."
        )
    payload = path.read_text(encoding="utf-8")
    if fmt != "flake8" and not payload.strip():
        raise ReportError(f"{fmt} report {path} is empty; a scanner that wrote nothing has not reported 'clean'")
    try:
        return PARSERS[fmt](payload)
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        raise ReportError(f"{path} is not readable as a {fmt} report: {exc}") from exc


def counts_by_severity(findings: list[Finding]) -> dict[str, int]:
    return {severity: sum(1 for f in findings if f.severity == severity) for severity in SEVERITIES}


def at_or_above(findings: list[Finding], threshold: str) -> list[Finding]:
    """Findings the gate judges. ``any`` takes everything; ``never`` takes nothing.

    ``never`` is report-only: skips are listed in the summary but judged by nothing (#23596)."""
    if threshold == "never":
        return []
    if threshold == "any":
        return list(findings)
    ceiling = SEVERITIES.index(threshold)
    return [f for f in findings if f.skip_reason or SEVERITIES.index(f.severity) <= ceiling]


def _names(finding: Finding) -> set[str]:
    """Every identifier a finding answers to: its primary id and its aliases (#16222)."""
    # An allowance can acknowledge an advisory, never missing audit coverage.
    if finding.skip_reason:
        return set()
    return {finding.identifier, *finding.aliases}


def not_allowed(findings: list[Finding], allowed_ids: set[str]) -> list[Finding]:
    """The findings the gate still judges after the recorded allowance is applied."""
    return [finding for finding in findings if not _names(finding) & allowed_ids]


def stale_allowances(findings: list[Finding], allowed_ids: set[str]) -> list[str]:
    """Allowed identifiers the scanner no longer reports.

    A numeric allowance ("tolerate 4") is satisfied by any four findings, so four
    fixed advisories replaced by four new ones is a silent pass. Naming each one
    removes that, but only if the list is forced to shrink: an entry the scanner
    has stopped reporting is a failure here, not a harmless leftover.
    """
    return sorted(allowed_ids - set().union(*(_names(finding) for finding in findings)))


def _verdict_line(threshold: str, judged: int, allowed_ids: set[str]) -> str:
    """One sentence saying what this step's result does and does not mean."""
    if threshold == "never":
        return (
            "**This step does not gate.** Its result is a report only — a green tick here is not "
            "a statement that the tree is clean. See the decision recorded in `security.yml`."
        )
    scope = "any severity" if threshold == "any" else f"severity {threshold} or worse"
    suffix = f", with {len(allowed_ids)} recorded allowance(s)" if allowed_ids else ""
    verdict = "FAIL" if judged else "PASS"
    return f"**{verdict}** — {judged} unallowed finding(s) at {scope}{suffix}."


def render(
    title: str,
    findings: list[Finding],
    threshold: str,
    allowed_ids: set[str],
    sample: int = 10,
    osv_cleared: list[str] | None = None,
) -> str:
    """The markdown block written to the run page and the log."""
    counts = counts_by_severity(findings)
    judged = not_allowed(at_or_above(findings, threshold), allowed_ids)
    lines = [f"## {title}", "", "| Severity | Findings |", "| --- | ---: |"]
    lines += [f"| {severity} | {counts[severity]} |" for severity in SEVERITIES]
    lines += [f"| **total** | **{len(findings)}** |", ""]
    lines.append(_verdict_line(threshold, len(judged), allowed_ids))
    if allowed_ids:
        lines += ["", f"Recorded allowances: {', '.join('`' + i + '`' for i in sorted(allowed_ids))}"]
    if osv_cleared:
        lines += ["", "Skips cleared by OSV", "", *(f"- `{location}`" for location in osv_cleared)]
    if skipped := [f for f in findings if f.skip_reason]:
        lines += ["", "Skipped dependencies remaining (unaudited or unresolved)", ""]
        lines += [f"- `{f.location}` — {f.skip_reason}" for f in skipped]
        judged = [f for f in judged if not f.skip_reason]
    if judged:
        lines += ["", f"Findings judged by this gate (first {sample}):", ""]
        lines += [f"- `{f.identifier}` [{f.severity}] {f.location}" for f in judged[:sample]]
        if len(judged) > sample:
            lines.append(f"- …and {len(judged) - sample} more; the full report is in the run artifacts.")
    return "\n".join(lines)


def emit(text: str) -> None:
    """Print, and append to the GitHub step summary when running in Actions."""
    print(text)  # noqa: print
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write(text + "\n")


def recorded_npm_allowances(today: "date | None" = None) -> "tuple[set[str], list[str]]":
    """The unexpired advisory ids from the ONE recorded source (#17890, #17889).

    `npm_audit_exceptions.ADVISORY_EXCEPTIONS` is the owner-decision record, and
    `npm_audit_gate.py` has always honoured it. This gate parses a report that
    workflow never produced, so the same advisory was judged by one gate and
    invisible to the other: the braces exception (GHSA-vfj7-8cjw-p6xm, owner
    decision 2026-10-03, retired 2026-10-23) was live in `frontend-test.yml` and absent here, which
    failed `security.yml` on ten open PRs at once.

    The alternative — repeating the ids as `--allow-id` in the workflow — would
    put the same judgement in two places, which is the defect, not the fix.

    Returns (live ids, expired ids). Expiry is honoured here: an elapsed
    exception is NOT allowed, so the record cannot outlive its decision.
    """
    try:
        from npm_audit_exceptions import ADVISORY_EXCEPTIONS  # noqa: PLC0415
    except ImportError:  # pragma: no cover - the gate must not vanish if the record moves
        return set(), []
    today = today or date.today()
    live, expired = set(), []
    for advisory_id, exception in ADVISORY_EXCEPTIONS.items():
        if date.fromisoformat(exception.expires) >= today:
            live.add(advisory_id)
        else:
            expired.append(advisory_id)
    return live, sorted(expired)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", required=True, choices=sorted(PARSERS), help="report format to parse")
    parser.add_argument("--report", required=True, type=Path, help="path the scanner wrote")
    parser.add_argument(
        "--installed-versions", type=Path, metavar="PATH", help="{name: version} of the audited interpreter"
    )
    parser.add_argument("--osv-report", type=Path, metavar="PATH", help="pip-audit -s osv JSON for skipped packages")
    parser.add_argument("--title", required=True, help="heading for the job-summary block")
    parser.add_argument(
        "--fail-on",
        required=True,
        choices=(*SEVERITIES, "any", "never"),
        help="fail on findings at this severity or worse; 'any' for every finding; 'never' to report only",
    )
    parser.add_argument(
        "--allow-id",
        action="append",
        default=[],
        metavar="ID",
        help=(
            "tolerate this specific finding id (advisory, package or rule). Repeatable. An id the "
            "scanner no longer reports fails the step, so the list has to shrink as findings are fixed."
        ),
    )
    return parser


def _recorded_ids(fmt: str) -> set[str]:
    # Honour the recorded exceptions; `npm_audit_gate.py` still POLICES them.
    # Staleness is deliberately not re-checked here -- two enforcement points
    # for one record means two places to fix when an advisory clears.
    recorded: set[str] = set()
    if fmt == "npm-audit":
        recorded, expired = recorded_npm_allowances()
        for advisory_id in expired:
            print(  # noqa: print
                f"::warning::security scan gate: recorded exception {advisory_id} EXPIRED — "
                f"it is no longer honoured here; see npm_audit_exceptions.py",
                file=sys.stderr,
            )

    return recorded


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    allowed_ids = set(args.allow_id)

    recorded = _recorded_ids(args.format)
    allowed_ids |= recorded
    cleared = []
    try:
        if args.osv_report and args.format != "pip-audit":
            raise ReportError("--osv-report requires --format pip-audit")
        findings = read_report(args.report, args.format)
        if args.osv_report:
            findings, cleared = _apply_osv(findings, args.osv_report, args.installed_versions)
    except (ReportError, OSError, ValueError) as exc:
        print(f"::error::security scan gate: {exc}", file=sys.stderr)  # noqa: print
        return 1

    emit(render(args.title, findings, args.fail_on, allowed_ids, osv_cleared=cleared))
    return _exit_code(args, findings, allowed_ids, recorded)


def _exit_code(args: argparse.Namespace, findings: list[Finding], allowed_ids: set[str], recorded: set[str]) -> int:
    stale = stale_allowances(findings, allowed_ids - recorded)
    if stale:
        print(  # noqa: print
            f"::error::security scan gate: {args.title} — allowance(s) {stale} name findings the "
            f"scanner no longer reports. Remove them; an allowance that matches nothing tolerates "
            f"whatever appears next.",
            file=sys.stderr,
        )
        return 1

    judged = not_allowed(at_or_above(findings, args.fail_on), allowed_ids)
    if judged:
        print(  # noqa: print
            f"::error::security scan gate: {args.title} — {len(judged)} unallowed finding(s) at or "
            f"above '{args.fail_on}'. Fix the finding; do not re-add '|| true'.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
