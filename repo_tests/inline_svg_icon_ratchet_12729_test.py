# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A component draws its icons through the shared ``Icon``, not with a drawing of its own (#12729).

**The rule.** An ``<svg>`` in a ``.vue`` template, and an ``<svg`` or ``h('svg'`` in a ``.ts`` or
``.tsx`` file, is refused unless its file is listed here with the exact number of them.
``DRAWINGS`` is the stated exception: a chart, diagram, gauge, logo or computed drawing, or a
place the component cannot be used, each with its reason and issue. ``PENDING`` holds icons not
yet moved onto ``Icon``; it only goes down (against the base, #19283). A new icon is
``<Icon name="...">``, with a new name in the kit's ``BaseIcon.vue`` if none fits.

**A new drawing** adds its ``DRAWINGS`` entry, with reason and issue, as a recorded exception
(the form of #18688). A file whose ``DRAWINGS`` number rises while its ``PENDING`` number falls
is refused: that is an icon moved from one table into the other.

**The boundary.** Read under ``ROOTS``: ``.vue`` files from the first root ``<template`` to the
last ``</template>``, HTML comments removed; ``.ts``/``.tsx`` files that are no test, comment
lines removed. Not read, so a drawing there passes: ``v-html``, an imported or linked ``.svg``
file, ``<component is="svg">``, ``createElementNS``, ``.js`` files.

**A root that joins.** The admin app joined with #24451. Its ``PENDING`` entries are its first
measurement, so the comparison with the base reads only the roots the base already had.

A drawing and a pending icon in one file are counted together, so the tables say how many
drawings a file may hold, not which one is which.
"""

from __future__ import annotations

import re
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_file_present, base_table, raised_entries
from repo_tests._reach import declare

from tools.lint._comment_syntax import code_lines, strip_html_comments

ROOTS = ("autobot-frontend/src", "libs/autobot-ui/src", "autobot-slm-frontend/src")
_TEMPLATE = re.compile(r"<template(?=[\s>])[^>]*>(.*)</template>", re.S)
_SVG = re.compile(r"<svg(?=[\s/>])")
_SCRIPT_SVG = re.compile(r"""<svg(?=[\s/>])|\bh\(\s*['"]svg['"]""")
_TEST_FILE = re.compile(r"(^|/)__tests__/|\.(test|spec)\.tsx?$")
_ISSUE = re.compile(r"(#\d+|https://github\.com/\S+/issues/\d+)")

# The exception: file -> (number of drawings, why an icon cannot replace them, issue).
DRAWINGS: dict[str, tuple[int, str, str]] = {
    "autobot-frontend/src/components/layout/NavItemIcon.vue": (1, "draws the path data of the nav registry", "#12729"),
    "autobot-frontend/src/components/theme/EmberThemeToggle.vue": (
        9,
        "shows the sprite symbols of index.html as a set",
    ),
    "autobot-frontend/src/components/analytics/CodeEvolutionTimeline.vue": (1, "timeline chart", "#12729"),
    "autobot-frontend/src/components/analytics/CodeQualityDashboard.vue": (2, "score ring and line chart", "#12729"),
    "autobot-frontend/src/components/analytics/CodeReviewDashboard.vue": (1, "donut chart", "#12729"),
    "autobot-frontend/src/components/analytics/HealthScoreGauge.vue": (1, "gauge", "#12729"),
    "autobot-frontend/src/components/analytics/LLMPatternDashboard.vue": (1, "chart", "#12729"),
    "autobot-frontend/src/components/analytics/LogPatternDashboard.vue": (1, "sparkline", "#12729"),
    "autobot-frontend/src/components/analytics/PerformanceAnalysisDashboard.vue": (1, "score ring", "#12729"),
    "autobot-frontend/src/components/analytics/TechnicalDebtDashboard.vue": (2, "donut and line chart", "#12729"),
    "autobot-frontend/src/components/analytics/UnwiredTrackerTile.vue": (1, "sparkline", "#12729"),
    "autobot-frontend/src/components/llc/Sparkline.vue": (1, "sparkline", "#12729"),
    "autobot-frontend/src/components/visualizations/SystemArchitectureDiagram.vue": (
        2,
        "diagram and its minimap",
        "#12729",
    ),
    "autobot-frontend/src/components/visualizations/WorkflowVisualization.vue": (1, "workflow graph", "#12729"),
    "autobot-frontend/src/components/workflow/WorkflowCanvas.vue": (1, "connection lines", "#12729"),
    "autobot-frontend/src/views/ErrorMonitoringView.vue": (1, "sparkline", "#12729"),
    "autobot-frontend/src/views/llc/GanttTimelineView.vue": (1, "Gantt chart", "#12729"),
    "autobot-frontend/src/views/llc/SprintBoardView.vue": (1, "burndown chart", "#12729"),
    "libs/autobot-ui/src/components/BaseIcon.vue": (1, "the icon component itself", "#24451"),
    "libs/autobot-ui/src/components/BrandMark.vue": (1, "logo", "#12729"),
    "autobot-frontend/src/embed/AutobotWidget.ts": (
        3,
        "embedded widget: its shadow root gets WIDGET_STYLES only, not the component's styles",
        "#12729",
    ),
    "autobot-frontend/src/utils/cacheManagement.ts": (
        3,
        "markup string set as innerHTML outside the Vue app, where no component can sit",
        "#12729",
    ),
}

# Icons still inline. Down-only: delete an entry when its file uses Icon (#12729).
PENDING: dict[str, int] = {
    "autobot-frontend/src/components/analytics/CodeGenerationDashboard.vue": 10,
    "autobot-frontend/src/components/analytics/CodebaseAnalytics.vue": 5,
    "autobot-frontend/src/components/analytics/LLMPatternDashboard.vue": 5,
    "autobot-frontend/src/components/knowledge/KnowledgeVerificationQueue.vue": 2,
    "autobot-frontend/src/components/knowledge/connectors/ConnectorManager.vue": 2,
    "autobot-frontend/src/components/knowledge/connectors/ConnectorStatusCard.vue": 5,
    "autobot-frontend/src/components/plugins/CapabilityApprovalDialog.vue": 1,
    "autobot-frontend/src/components/workflow/WorkflowNotificationConfig.vue": 1,
    "autobot-frontend/src/views/PluginsView.vue": 15,
    "autobot-frontend/src/views/WorkflowBuilderView.vue": 18,
    "autobot-frontend/src/views/llc/BacklogView.vue": 1,
    # The admin app (#24451).
    "autobot-slm-frontend/src/components/AddNodeModal.vue": 13,
    "autobot-slm-frontend/src/components/DeploymentWizard.vue": 3,
    "autobot-slm-frontend/src/components/FullTreeDriftPanel.vue": 1,
    "autobot-slm-frontend/src/components/InfrastructureWizard.vue": 2,
    "autobot-slm-frontend/src/components/RedisServicePanel.vue": 10,
    "autobot-slm-frontend/src/components/UpdateAllPollBanner.vue": 1,
    "autobot-slm-frontend/src/components/UpdateNotification.vue": 2,
    "autobot-slm-frontend/src/components/common/CodeSyncBadge.vue": 1,
    "autobot-slm-frontend/src/components/common/Sidebar.vue": 22,
    "autobot-slm-frontend/src/components/common/TabbedRouteLayout.vue": 1,
    "autobot-slm-frontend/src/components/fleet/AssignNPURoleModal.vue": 1,
    "autobot-slm-frontend/src/components/fleet/FleetEmptyState.vue": 1,
    "autobot-slm-frontend/src/components/fleet/FleetSummary.vue": 5,
    "autobot-slm-frontend/src/components/fleet/FleetToolsTab.vue": 8,
    "autobot-slm-frontend/src/components/fleet/LoadBalancingView.vue": 2,
    "autobot-slm-frontend/src/components/fleet/NPUDetailsPanel.vue": 3,
    "autobot-slm-frontend/src/components/fleet/NPUPerformanceMetrics.vue": 5,
    "autobot-slm-frontend/src/components/fleet/NPUWorkerMonitor.vue": 5,
    "autobot-slm-frontend/src/components/fleet/NPUWorkersTab.vue": 7,
    "autobot-slm-frontend/src/components/fleet/NodeCard.vue": 16,
    "autobot-slm-frontend/src/components/fleet/NodeLifecyclePanel.vue": 10,
    "autobot-slm-frontend/src/components/fleet/NodeServicesPanel.vue": 11,
    "autobot-slm-frontend/src/components/fleet/ServiceLogsModal.vue": 1,
    "autobot-slm-frontend/src/components/monitoring/GrafanaDashboard.vue": 1,
    "autobot-slm-frontend/src/components/orchestration/NodeHealthCard.vue": 3,
    "autobot-slm-frontend/src/components/orchestration/PostSyncActionBadges.vue": 2,
    "autobot-slm-frontend/src/components/orchestration/RestartConfirmDialog.vue": 2,
    "autobot-slm-frontend/src/components/orchestration/ServiceActionButtons.vue": 6,
    "autobot-slm-frontend/src/views/BackupsView.vue": 1,
    "autobot-slm-frontend/src/views/CodeSyncView.vue": 27,
    "autobot-slm-frontend/src/views/DeploymentsView.vue": 26,
    "autobot-slm-frontend/src/views/FleetOverview.vue": 5,
    "autobot-slm-frontend/src/views/InfrastructureView.vue": 3,
    "autobot-slm-frontend/src/views/LoginView.vue": 7,
    "autobot-slm-frontend/src/views/MaintenanceView.vue": 11,
    "autobot-slm-frontend/src/views/MonitoringView.vue": 2,
    "autobot-slm-frontend/src/views/OrchestrationView.vue": 4,
    "autobot-slm-frontend/src/views/PerformanceView.vue": 1,
    "autobot-slm-frontend/src/views/ReplicationView.vue": 14,
    "autobot-slm-frontend/src/views/SSOCallbackView.vue": 1,
    "autobot-slm-frontend/src/views/SettingsView.vue": 1,
    "autobot-slm-frontend/src/views/SharedLinksView.vue": 5,
    "autobot-slm-frontend/src/views/SystemUpdatesTab.vue": 1,
    "autobot-slm-frontend/src/views/ToolsView.vue": 13,
    "autobot-slm-frontend/src/views/monitoring/AlertsMonitor.vue": 5,
    "autobot-slm-frontend/src/views/monitoring/ErrorMonitor.vue": 1,
    "autobot-slm-frontend/src/views/monitoring/GrafanaDashboards.vue": 3,
    "autobot-slm-frontend/src/views/monitoring/MetricsDetailsView.vue": 3,
    "autobot-slm-frontend/src/views/monitoring/SystemMonitor.vue": 3,
    "autobot-slm-frontend/src/views/monitoring/admin/AdminMonitoringView.vue": 6,
    "autobot-slm-frontend/src/views/performance/AlertRulesView.vue": 1,
    "autobot-slm-frontend/src/views/performance/PerformanceOverview.vue": 1,
    "autobot-slm-frontend/src/views/performance/SLODashboard.vue": 1,
    "autobot-slm-frontend/src/views/security/TlsSettingsTab.vue": 5,
    "autobot-slm-frontend/src/views/settings/BackendSettings.vue": 2,
    "autobot-slm-frontend/src/views/settings/DisposalPolicySettings.vue": 1,
    "autobot-slm-frontend/src/views/settings/FindingsPolicySettings.vue": 1,
    "autobot-slm-frontend/src/views/settings/GeneralSettings.vue": 7,
    "autobot-slm-frontend/src/views/settings/MonitoringSettings.vue": 4,
    "autobot-slm-frontend/src/views/settings/NotificationsSettings.vue": 2,
    "autobot-slm-frontend/src/views/settings/SecuritySettings.vue": 1,
    "autobot-slm-frontend/src/views/settings/admin/BudgetAuditView.vue": 1,
    "autobot-slm-frontend/src/views/settings/admin/CacheSettings.vue": 11,
    "autobot-slm-frontend/src/views/settings/admin/LLMFallbacksView.vue": 1,
    "autobot-slm-frontend/src/views/settings/admin/LLMSettings.vue": 4,
    "autobot-slm-frontend/src/views/settings/admin/LogForwardingSettings.vue": 13,
    "autobot-slm-frontend/src/views/settings/admin/NPUWorkersSettings.vue": 14,
    "autobot-slm-frontend/src/views/settings/admin/PersonalitySettings.vue": 1,
    "autobot-slm-frontend/src/views/settings/admin/PromptsSettings.vue": 10,
    "autobot-slm-frontend/src/views/settings/admin/SSOSettings.vue": 2,
    "autobot-slm-frontend/src/views/settings/admin/SecretsSettings.vue": 1,
    "autobot-slm-frontend/src/views/settings/admin/UserManagementSettings.vue": 19,
    "autobot-slm-frontend/src/views/tools/ToolsLayout.vue": 2,
    "autobot-slm-frontend/src/views/tools/admin/AgentsTool.vue": 8,
    "autobot-slm-frontend/src/views/tools/admin/BrowserTool.vue": 7,
    "autobot-slm-frontend/src/views/tools/admin/FileBrowserTool.vue": 9,
    "autobot-slm-frontend/src/views/tools/admin/MCPTool.vue": 13,
    "autobot-slm-frontend/src/views/tools/admin/NoVNCTool.vue": 2,
    "autobot-slm-frontend/src/views/tools/admin/TerminalTool.vue": 1,
    "autobot-slm-frontend/src/views/tools/admin/VoiceTool.vue": 4,
}

# Non-vacuity: a moved tree or a broken glob scans nothing and reports the same 0 as a clean one.
REACH_SOURCE_FILES = declare(
    "inline-svg-icon-source-files",
    discover=lambda root: [p.relative_to(root).as_posix() for p in source_files(root)],
    roots=ROOTS,
    floor=1815,  # #24451: the admin app joined the roots; 1879 measured, no base declaration (#19676)
    growth=120,
    skips=0,
    what=".vue, .ts and .tsx files scanned for hand-drawn <svg>",
)


def source_files(root: Path) -> list[Path]:
    files = (path for top in ROOTS for suffix in ("vue", "ts", "tsx") for path in (root / top).rglob(f"*.{suffix}"))
    return sorted(path for path in files if not _TEST_FILE.search(path.relative_to(root).as_posix()))


def drawings_in(path: Path) -> int:
    """How many hand-drawn ``<svg`` *path* holds, comments aside."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".vue":
        template = _TEMPLATE.search(strip_html_comments(text))
        return len(_SVG.findall(template.group(1))) if template else 0
    code = "\n".join(line.text for line in code_lines(text, name="source.ts"))
    return len(_SCRIPT_SVG.findall(code))


def inline_svgs(root: Path) -> dict[str, int]:
    """``{"<file>": number of drawings}`` for every file under *root* that has one."""
    counts = {path.relative_to(root).as_posix(): drawings_in(path) for path in source_files(root)}
    return {name: count for name, count in counts.items() if count}


def allowed() -> dict[str, int]:
    files = DRAWINGS.keys() | PENDING.keys()
    return {f: DRAWINGS.get(f, (0,))[0] + PENDING.get(f, 0) for f in files}


def over(found: dict[str, int], limits: dict[str, int]) -> dict[str, int]:
    return {f: count for f, count in found.items() if count > limits.get(f, 0)}


def under(pending: dict[str, int], roots: tuple[str, ...]) -> dict[str, int]:
    """The entries of *pending* that lie under one of *roots*."""
    return {f: count for f, count in pending.items() if f.startswith(tuple(f"{root}/" for root in roots))}


def moved_into_drawings(
    drawings: dict[str, tuple], base_drawings: dict[str, tuple], pending: dict[str, int], base_pending: dict[str, int]
) -> list[str]:
    """Files whose ``DRAWINGS`` number rose while their ``PENDING`` number fell."""
    return sorted(
        f
        for f, entry in drawings.items()
        if entry[0] > base_drawings.get(f, (0,))[0] and pending.get(f, 0) < base_pending.get(f, 0)
    )


class TestTheDetectorWorksBeforeItsOutputIsRead:
    def _w(self, root: Path, name: str, body: str) -> str:
        rel = f"{ROOTS[0]}/{name}"
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body, encoding="utf-8")
        return rel

    def test_an_inline_icon_is_flagged(self, tmp_path: Path) -> None:
        rel = self._w(
            tmp_path,
            "A.vue",
            '<template>\n<button><svg viewBox="0 0 24 24">\n<path d="M5 13l4 4L19 7"/></svg></button>\n</template>\n',
        )
        assert over(inline_svgs(tmp_path), {}) == {rel: 1}

    def test_the_shared_icon_passes(self, tmp_path: Path) -> None:
        self._w(tmp_path, "B.vue", '<template><button><Icon name="check" /></button></template>\n')
        assert inline_svgs(tmp_path) == {}

    def test_a_listed_file_passes_and_one_more_does_not(self, tmp_path: Path) -> None:
        rel = self._w(tmp_path, "C.vue", '<template><svg><polyline :points="p" /></svg></template>\n')
        assert over(inline_svgs(tmp_path), {rel: 1}) == {}
        self._w(tmp_path, "C.vue", "<template><svg><polyline /></svg><svg/></template>\n")
        assert over(inline_svgs(tmp_path), {rel: 1}) == {rel: 2}

    def test_nested_templates_are_read_and_comments_and_script_are_not(self, tmp_path: Path) -> None:
        rel = self._w(
            tmp_path,
            "D.vue",
            "<!-- drew this <svg> by hand -->\n<template><template v-if='a'><i /></template><svg></svg>\n"
            "<!-- <svg></svg> --></template>\n<script setup>\nconst s = '<svg></svg>'\n</script>\n",
        )
        assert inline_svgs(tmp_path) == {rel: 1}

    def test_a_root_template_with_attributes_is_read(self, tmp_path: Path) -> None:
        rel = self._w(tmp_path, "E.vue", '<template lang="html">\n<div><svg></svg></div>\n</template>\n')
        assert inline_svgs(tmp_path) == {rel: 1}

    def test_a_drawing_built_in_script_is_flagged_and_one_in_a_comment_or_test_is_not(self, tmp_path: Path) -> None:
        body = (
            "/**\n *   <svg class='icon'>\n */\n// <svg>\nconst a = h('svg', {}, [])\n"
            'const b = h(\n  "svg",\n)\nel.innerHTML = `<svg width="16"></svg>`\n'
        )
        rel = self._w(tmp_path, "F.ts", body)
        self._w(tmp_path, "F.test.ts", body)
        self._w(tmp_path, "__tests__/G.ts", body)
        assert inline_svgs(tmp_path) == {rel: 3}

    def test_the_stated_boundary_still_passes(self, tmp_path: Path) -> None:
        """The docstring's "not read" list; when one of these starts to be read, the docstring changes too."""
        self._w(
            tmp_path,
            "H.vue",
            '<template><div v-html="mark" /><img src="./a.svg" /><component is="svg" /></template>\n',
        )
        self._w(tmp_path, "I.ts", "import mark from './a.svg?raw'\ndocument.createElementNS(NS, 'svg')\n")
        self._w(tmp_path, "J.js", "el.innerHTML = '<svg></svg>'\n")
        assert inline_svgs(tmp_path) == {}

    def test_a_root_that_joins_starts_at_its_first_measurement(self) -> None:
        pending = {"a/src/A.vue": 2, "b/src/B.vue": 3}
        assert raised_entries(under(pending, ("a/src",)), {"a/src/A.vue": 1}) == {"a/src/A.vue": (1, 2)}
        assert under(pending, ("a/src", "b/src")) == pending
        assert under({"a/src-other/C.vue": 1}, ("a/src",)) == {}

    def test_an_icon_moved_into_drawings_is_caught_and_a_new_chart_is_not(self) -> None:
        base = {"A.vue": (1, "chart", "#1")}
        raised = {"A.vue": (2, "chart", "#1")}
        assert moved_into_drawings(raised, base, {}, {"A.vue": 1}) == ["A.vue"]
        assert moved_into_drawings(raised, base, {"A.vue": 1}, {"A.vue": 1}) == []
        assert moved_into_drawings({"B.vue": (1, "chart", "#1")}, {}, {}, {}) == []


def test_every_drawing_records_its_reason_and_issue() -> None:
    bad = [
        f for f, (count, reason, issue) in DRAWINGS.items() if count < 1 or not reason or not _ISSUE.fullmatch(issue)
    ]
    assert not bad, f"DRAWINGS entries without a count, a reason or an issue: {bad}"


def test_no_inline_svg_beyond_the_listed_ones() -> None:
    root = repo_root()
    for top in ROOTS:
        assert (root / top).is_dir(), f"{top} has moved; this guard reads it by path"
    REACH_SOURCE_FILES.examined(root)
    now = inline_svgs(root)
    new = over(now, allowed())
    assert not new, (
        f"hand-drawn <svg> (#12729): {new}. An icon is <Icon name=...> (the kit's BaseIcon.vue); "
        "a chart, diagram, gauge or logo is listed in DRAWINGS with its reason."
    )
    stale = {f: limit for f, limit in allowed().items() if now.get(f, 0) < limit}
    assert not stale, f"listed <svg> are gone: {stale}; lower or delete them in PENDING or DRAWINGS (#12729)."


def test_the_pending_list_was_not_raised_against_the_base() -> None:
    this = ("repo_tests/inline_svg_icon_ratchet_12729_test.py",)
    if not base_file_present(repo_root(), this):
        return  # new at this base
    base_pending = base_table(repo_root(), this, "PENDING")
    raised = raised_entries(under(PENDING, base_table(repo_root(), this, "ROOTS")), base_pending)
    assert not raised, f"PENDING entries rose or were added against the base (#12729): {raised}; it only goes down."
    moved = moved_into_drawings(DRAWINGS, base_table(repo_root(), this, "DRAWINGS"), PENDING, base_pending)
    assert not moved, f"DRAWINGS rose while PENDING fell in the same file (#12729): {moved}; use <Icon> for an icon."
