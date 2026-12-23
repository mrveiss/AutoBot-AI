#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Match pip-audit skips against an OSV-backed report and the installed versions (#23596).

pip-audit's JSON writes a skipped dependency as ``{"name", "skip_reason"}`` with NO version
(``pip_audit/_format/json.py``), so the version a skip stands for has to come from the audited
interpreter. The workflow writes that evidence as ``{name: version}``; a skip whose version
cannot be established is never cleared. Plain dict-level helpers, so the gate keeps its size.

The repo root must already be importable: the gate puts it on ``sys.path`` before importing this
module, and the workflow runs the collector with ``PYTHONPATH=.``.
"""

import dataclasses
import json
import re
import sys
from pathlib import Path

from autobot_shared.report_error import ReportError


def normalise(name: str) -> str:
    """PEP 503 name normalisation."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _normalised_versions(pairs) -> dict[str, str]:
    """Normalise every name; two equivalent names with different versions are a conflict (fail)."""
    versions: dict[str, str] = {}
    for name, version in pairs:
        key = normalise(name)
        if versions.setdefault(key, version) != version:
            raise ReportError(f"conflicting installed versions for {key}: {versions[key]} and {version}")
    return versions


def load_installed(path: Path) -> dict[str, str]:
    """``{normalised name: version}`` written under the audited interpreter."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or not all(isinstance(v, str) for v in document.values()):
            raise TypeError("expected a name -> version mapping")
    except (OSError, ValueError, TypeError) as exc:
        raise ReportError(f"{path} is not readable as installed-version evidence: {exc}") from exc
    return _normalised_versions(document.items())


def collect_installed() -> dict[str, str]:
    """Installed distributions of THIS interpreter, PEP 503 names, conflicts rejected."""
    import importlib.metadata as metadata

    pairs = [(d.metadata["Name"], d.version) for d in metadata.distributions() if d.metadata["Name"]]
    return _normalised_versions(pairs)


def main(argv: list[str]) -> int:
    """``python pip_audit_osv.py OUT.json``: write the evidence the gate's ``--installed-versions`` reads."""
    try:
        Path(argv[0]).write_text(json.dumps(collect_installed()), encoding="utf-8")
    except ReportError as exc:
        print(f"::error::installed-version evidence: {exc}", file=sys.stderr)  # noqa: print
        return 1
    return 0


def resolve_key(dependency: dict, installed: dict[str, str]) -> tuple[str, str] | None:
    """``(name, version)`` for a row, taking the version from the row or else the evidence."""
    name = dependency.get("name")
    if not isinstance(name, str) or not name:
        return None
    version = dependency.get("version") or installed.get(normalise(name))
    return (normalise(name), version) if isinstance(version, str) and version else None


def clean_keys(skipped: set[tuple[str, str]], osv_rows: list[dict], installed: dict[str, str]):
    """Return ``(clean, rows_with_findings)``: keys with one clean OSV row and no conflicting row.

    A clean row must carry its own explicit version: one inherited from the installed evidence
    would let a row that names no version vouch for whatever is installed."""
    clean, unresolved, flagged = set(), set(), []
    for row in osv_rows:
        key = resolve_key(row, installed)
        if key not in skipped:
            continue
        if "skip_reason" not in row and row.get("vulns") == [] and row.get("version"):
            clean.add(key)
            continue
        unresolved.add(key)
        flagged.append(row)
    return clean - unresolved, flagged


def skip_key(dependency: dict) -> tuple[str, str] | None:
    """``(name, version or "")`` of a skipped row; the version is filled from the evidence later."""
    name = dependency.get("name")
    if not isinstance(name, str) or not name:
        return None
    return normalise(name), str(dependency.get("version") or "")


def is_installed(key: tuple[str, str] | None, installed: dict[str, str]) -> bool:
    """True only when the evidence shows exactly this version, even when the skip row names one."""
    return bool(key and key[1]) and installed.get(key[0]) == key[1]


def with_installed_version(finding, installed: dict[str, str]):
    """Give a skip finding the version the audited interpreter has installed (pip-audit omits it)."""
    if not finding.skip_reason or not finding.package_key or finding.package_key[1]:
        return finding
    version = installed.get(finding.package_key[0])
    if not version:
        return finding
    return dataclasses.replace(
        finding, location=f"{finding.location}=={version}", package_key=(finding.package_key[0], version)
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
