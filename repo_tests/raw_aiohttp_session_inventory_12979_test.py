# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Guard: every raw ``aiohttp.ClientSession(...)`` is recorded and says why it is raw (#12979).

**Scope** (``RATCHET_BASELINES.md`` rule 1): every tracked ``*.py`` file except tests,
caches, archived copies and the two sanctioned owners in ``EXEMPT``. This is the one
inventory: it replaced a total-only ceiling for ``autobot-backend/`` and a second list for
the rest of the tree.

Outbound HTTP goes through ``autobot_shared.http_client.get_http_client()``. A raw session
stays only where the pooled client cannot serve the call, and then:

* ``INVENTORY`` records the file and its count, and may only shrink;
* each construction carries ``# raw-session: <reason>`` on its line or in the comment
  block directly above it;
* the file satisfies its ``CATEGORY``, a predicate over the **code**. A baseline and its
  measurement edited together would pass a bare count (#17970); a new per-request session
  in an ordinary library module matches no category, whatever number is written here.

``LEFT`` names the files whose sites carry no reason yet because another open branch holds
the file. It may only shrink: once every site in such a file states its reason, the entry
must go.

Refs #12979, #12992, #13041, #17970.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from repo_tests._paths import repo_root
from repo_tests._raw_aiohttp_session import Site, client_session_sites, has_reason, scan_paths

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._main_guard import has_main_guard
from tools.lint._scan_helpers import tracked_paths

#: Owners allowed to construct a session: the pooled client itself, and the SSRF guard,
#: whose job is handing callers a session pinned to a pre-resolved IP.
EXEMPT = frozenset(
    {
        "autobot_shared/http_client_manager.py",
        "autobot_shared/security/ssrf_guard.py",
    }
)

#: Directory names that are never part of the production surface.
EXCLUDED_DIR_NAMES = {"__pycache__", "tests", "test", ".pytest_cache", "node_modules"}
#: Substring marking archived or vendored copies that are not live code.
EXCLUDED_DIR_SUBSTRING = "archive"

_BACKEND = "autobot-backend/"
_SCRIPTS = "autobot-infrastructure/shared/scripts/"
_WINDOWS_WORKER = "autobot-npu-worker/resources/windows-npu-worker/"

#: Repo-relative path -> construction count. Lowering an entry is the only change that
#: needs no argument.
INVENTORY: dict[str, int] = {
    _BACKEND + "agent_loop/search/config_declared_provider.py": 1,
    _BACKEND + "api/marketplace_sources.py": 1,
    _BACKEND + "api/provider_auth.py": 1,
    _BACKEND + "content_reach/_url_guard.py": 1,
    _BACKEND + "knowledge/connectors/oauth_flow.py": 1,
    _BACKEND + "orchestration/dag_executor.py": 1,
    _BACKEND + "services/npu_client.py": 1,
    _BACKEND + "services/npu_pipeline/dispatcher.py": 1,
    _BACKEND + "services/npu_pipeline/npu_client.py": 1,
    _BACKEND + "services/slm_client.py": 1,
    _BACKEND + "skills/sync/mcp_transport.py": 1,
    _SCRIPTS + "analysis/npu_performance_measurement.py": 1,
    _SCRIPTS + "automated_testing_procedure.py": 1,
    _SCRIPTS + "monitoring_system.py": 2,
    _SCRIPTS + "phase_validation_system.py": 2,
    _SCRIPTS + "startup_coordinator.py": 1,
    _SCRIPTS + "utilities/demo_workflow_system.py": 3,
    _SCRIPTS + "utilities/diagnose_backend_timeout.py": 2,
    _SCRIPTS + "validate-native-deployment.py": 2,
    _SCRIPTS + "zero_downtime_deploy.py": 2,
    _WINDOWS_WORKER + "app/utils/backend_telemetry.py": 1,
    _WINDOWS_WORKER + "app/utils/http_retry.py": 1,
    "autobot-slm-backend/monitoring/performance_benchmark.py": 2,
    "autobot-slm-backend/monitoring/performance_monitor.py": 1,
    "autobot-slm-backend/scripts/remove_orphaned_node.py": 3,
    "autobot-slm-backend/slm/agent/agent.py": 1,
    "autobot_shared/paperclip_client.py": 1,
    "docs/examples/mcp_agent_workflows/base.py": 1,
}

#: Files whose reason is recorded here and not at the site: another open branch holds them.
LEFT: dict[str, str] = {
    _BACKEND + "content_reach/_url_guard.py": "SSRF-pinned connector; held by 24526-analyzer-copies",
    _SCRIPTS + "phase_validation_system.py": "not judged yet; held by 24445-stale-test-patches and others",
    "autobot-slm-backend/monitoring/performance_benchmark.py": "not judged yet; held by 19000-scan-not-keys",
    "autobot-slm-backend/monitoring/performance_monitor.py": "not judged yet; held by 19000-scan-not-keys",
}

#: Structural category of each inventory entry; each has a predicate below that reads the file.
CATEGORY: dict[str, str] = {
    _BACKEND + "agent_loop/search/config_declared_provider.py": "own-connector",
    _BACKEND + "api/marketplace_sources.py": "own-connector",
    _BACKEND + "api/provider_auth.py": "own-connector",
    _BACKEND + "content_reach/_url_guard.py": "own-connector",
    _BACKEND + "knowledge/connectors/oauth_flow.py": "own-connector",
    _BACKEND + "orchestration/dag_executor.py": "own-connector",
    _BACKEND + "services/npu_client.py": "long-lived",
    _BACKEND + "services/npu_pipeline/dispatcher.py": "long-lived",
    _BACKEND + "services/npu_pipeline/npu_client.py": "long-lived",
    _BACKEND + "services/slm_client.py": "long-lived",
    _BACKEND + "skills/sync/mcp_transport.py": "long-lived",
    _WINDOWS_WORKER + "app/utils/backend_telemetry.py": "foreign-runtime",
    _WINDOWS_WORKER + "app/utils/http_retry.py": "foreign-runtime",
    "autobot_shared/paperclip_client.py": "long-lived",
    "docs/examples/mcp_agent_workflows/base.py": "docs-example",
}
CATEGORY.update({path: "entrypoint" for path in INVENTORY if path not in CATEGORY})


def _tracked_python_files(root: Path) -> list[str]:
    """Every tracked ``*.py`` path, or fail: an empty list is not a clean tree."""
    # The one sanctioned enumeration (#15926): it scrubs the inherited GIT_DIR a hook
    # exports, anchors on cwd, and raises on an empty listing.
    paths = tracked_paths(root, "*.py")
    assert len(paths) > 3000, (
        f"tracked_paths returned {len(paths)} python paths from {root}; expected the whole tree. "
        "FIX THE ENUMERATION: a truncated listing reads exactly like a tree with no raw sessions."
    )
    return paths


def _is_test_or_archive(path: str) -> bool:
    """True when the repo-relative *path* is a test, cache or archived file."""
    for part in path.split("/")[:-1]:
        if part in EXCLUDED_DIR_NAMES or EXCLUDED_DIR_SUBSTRING in part:
            return True
    return is_test_filename(path, include_js=False)


def scoped_paths() -> list[str]:
    """The population this guard reads: tracked, non-test, non-exempt."""
    return [path for path in _tracked_python_files(repo_root()) if not _is_test_or_archive(path) and path not in EXEMPT]


def discovered() -> dict[str, int]:
    """Repo-relative path -> construction count, for every scoped file with any."""
    return {path: len(sites) for path, sites in scan_paths(repo_root(), scoped_paths()).items()}


# --- the instrument, before any count it produces is read -------------------


def test_the_detector_finds_a_known_construction() -> None:
    """A known positive, so a zero from the walk below means something.

    ``http_client_manager.py`` is exempt precisely *because* it constructs the shared
    session, which makes it the one file guaranteed to contain the thing being detected.
    """
    control = repo_root() / "autobot_shared/http_client_manager.py"
    sites = client_session_sites(control.read_text(encoding="utf-8"))
    assert sites, "detector found no construction in the pooled client itself: every count below is meaningless"


def test_every_exemption_matches_a_session_the_scan_would_otherwise_report() -> None:
    """An exemption that matches nothing is dead configuration that reads as authoritative (#15656)."""
    root = repo_root()
    tracked = set(_tracked_python_files(root))
    unreached = [path for path in sorted(EXEMPT) if path not in tracked or _is_test_or_archive(path)]
    assert not unreached, f"exempt paths this guard never scans, so the entry exempts nothing: {unreached}"
    inert = [path for path in sorted(EXEMPT) if not client_session_sites((root / path).read_text(encoding="utf-8"))]
    assert not inert, f"exempt owners that construct no session, so the entry must follow the call or go: {inert}"


def test_the_walk_reaches_the_tree_it_claims_to_scan() -> None:
    """The scope must be a real population, or the inventory check passes vacuously."""
    paths = scoped_paths()
    backend = [path for path in paths if path.startswith(_BACKEND)]
    assert len(backend) > 1000, f"backend scope collapsed to {len(backend)} files: fix the walk"
    assert len(paths) - len(backend) > 800, "scope outside autobot-backend/ collapsed: fix the walk"
    assert _BACKEND + "integrations/monitoring_integration.py" in paths, "scope did not reach the backend packages"
    assert "autobot_shared/paperclip_client.py" in paths, "scope did not reach autobot_shared/"


def test_the_exclusion_rules_are_the_recorded_ones() -> None:
    """A widened exclusion takes files out of the guard without a line in the inventory."""
    assert EXCLUDED_DIR_NAMES == {"__pycache__", "tests", "test", ".pytest_cache", "node_modules"}
    assert EXCLUDED_DIR_SUBSTRING == "archive"


# --- the substantive checks -------------------------------------------------


def test_no_raw_session_outside_the_recorded_inventory() -> None:
    """Sets, not totals: two populations can agree on a count and differ in membership."""
    found = discovered()
    added = sorted(set(found) - set(INVENTORY))
    removed = sorted(set(INVENTORY) - set(found))
    grew = sorted(p for p in set(found) & set(INVENTORY) if found[p] > INVENTORY[p])
    shrank = sorted(p for p in set(found) & set(INVENTORY) if found[p] < INVENTORY[p])

    assert not added and not grew, (
        "New raw aiohttp.ClientSession(...) construction(s) (#12979).\n"
        "Route the call through autobot_shared.http_client.get_http_client(): get_json()/post_json(), "
        "or tracked_request() when the response object itself must be inspected. A per-call session opens "
        "its own connector and bypasses the shared pool's sizing and active-request accounting.\n"
        f"  new files: {added}\n"
        f"  grown files: {[(p, INVENTORY[p], found[p]) for p in grew]}"
    )
    assert not removed and not shrank, (
        "Raw sessions were removed but INVENTORY still records them: lower the entries.\n"
        f"  gone: {removed}\n"
        f"  lowered: {[(p, INVENTORY[p], found[p]) for p in shrank]}"
    )


def _inventory_sources() -> Iterator[tuple[str, str, tuple[Site, ...]]]:
    root = repo_root()
    for path in sorted(INVENTORY):
        source = (root / path).read_text(encoding="utf-8")
        yield path, source, client_session_sites(source)


def test_every_recorded_construction_states_its_reason() -> None:
    """A construction with no ``raw-session:`` reason fails, unless its file is in ``LEFT``."""
    silent = [
        f"{path}:{site.lineno}"
        for path, source, sites in _inventory_sources()
        if path not in LEFT
        for site in sites
        if not has_reason(source, site.lineno)
    ]
    assert not silent, (
        "Raw sessions with no reason. Use the pooled client, or say why not with "
        "'# raw-session: <reason>' on the line or directly above it:\n  " + "\n  ".join(silent)
    )


def test_left_entries_are_recorded_and_still_needed() -> None:
    """``LEFT`` only shrinks: an entry needs an inventory line, a reason, and a site that still lacks one."""
    assert set(LEFT) <= set(INVENTORY), f"LEFT names files with no inventory entry: {set(LEFT) - set(INVENTORY)}"
    assert all(reason.strip() for reason in LEFT.values())
    stale = [
        path
        for path, source, sites in _inventory_sources()
        if path in LEFT and all(has_reason(source, site.lineno) for site in sites)
    ]
    assert not stale, f"every site in these files now states its reason, so drop them from LEFT: {stale}"


@pytest.mark.parametrize(
    "source,expected",
    [
        ('if __name__ == "__main__":\n    pass\n', True),
        ('if __name__ == "foo":\n    pass\n', False),
        ('if __name__ != "__main__":\n    pass\n', False),
        ('if __name__ in ("__main__",):\n    pass\n', False),
        ("if __name__ == other:\n    pass\n", False),
        ("x = 1\n", False),
    ],
)
def test_main_guard_requires_eq_and_the_main_constant(source: str, expected: bool) -> None:
    """Contrast fixtures: a lookalike comparison must not satisfy the ``entrypoint`` category."""
    assert has_main_guard(parse_cache.parse(source)) is expected


def _category_holds(path: str, category: str, source: str, sites: tuple[Site, ...]) -> bool:
    """Evaluate *category*'s predicate against the file's own code."""
    if category == "foreign-runtime":
        return path.startswith(_WINDOWS_WORKER)
    if category == "docs-example":
        return path.startswith("docs/")
    if category == "long-lived":
        # Every site stores or hands out the session instead of consuming it in one ``async with``.
        return bool(sites) and all(site.bound for site in sites)
    if category == "own-connector":
        # A connector (pinned address or TLS context) belongs to the session, not to a request.
        return bool(sites) and all({"connector", "**"} & set(site.keywords) for site in sites)
    if category == "entrypoint":
        return has_main_guard(parse_cache.parse(source))
    return False


def test_every_inventory_entry_satisfies_its_declared_category() -> None:
    """The half a baseline edit cannot satisfy (#17970)."""
    assert set(CATEGORY) == set(INVENTORY), "every inventory entry needs a category and vice versa"
    offenders = [
        (path, CATEGORY[path])
        for path, source, sites in _inventory_sources()
        if not _category_holds(path, CATEGORY[path], source, sites)
    ]
    assert not offenders, (
        "Inventory entries whose declared category is not true of the code:\n"
        + "\n".join(f"  {path}: claims {category}" for path, category in offenders)
        + "\nFix the code or convert the call. Do not widen the category."
    )


def test_every_category_is_one_of_the_declared_values() -> None:
    """A closed enum: a new category is a decision, not an edit."""
    assert set(CATEGORY.values()) <= {"entrypoint", "foreign-runtime", "long-lived", "docs-example", "own-connector"}


if __name__ == "__main__":  # pragma: no cover - convenience for a local re-measure
    for _path, _count in sorted(discovered().items()):
        print(f'    "{_path}": {_count},')
    pytest.main([__file__, "-q"])
