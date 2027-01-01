#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Emit the Python -> TypeScript constant mirrors that have no type to ride on (#22750).

``gen_frontend_types.py`` generates types and dict maps into ``workflow.ts``. The values here --
port defaults, the permission vocabularies, default categories, the dashboard layout bounds, the
approval categories and the default SSH port -- were hand-copied into the frontends and held equal
only by parity tests. Each is now one emitter that reads its Python source with ``ast`` (no import,
so no runtime dependencies) and renders a TypeScript ``const``; ``OUTPUTS`` says which file each
emitter's text lands in. ``gen_frontend_types.py`` writes and ``--check``s every output.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

HEADER = """// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// AUTO-GENERATED — DO NOT EDIT
//
// Source: autobot-infrastructure/shared/scripts/gen_frontend_constants.py
// Run `python3 autobot-infrastructure/shared/scripts/gen_frontend_types.py` to regenerate; the
// drift gate fails when a Python value changes and this file does not (#22750).

/* eslint-disable */
"""

SSOT_CONFIG = "autobot_shared/ssot_config.py"
CATEGORY_DEFAULTS_SRC = "autobot_shared/category_defaults.py"
TOOL_CATALOGUE = "autobot_shared/tool_catalogue.py"
SSOT_SSH = "autobot_shared/ssot_ssh.py"
PERMISSION_MATCHER = "autobot-backend/services/permission_matcher.py"
LLC_BUDGET = "autobot-backend/llc/models/budget.py"
SSOT_TLS = "autobot_shared/ssot_tls.py"
DASHBOARD_SCHEMA = "autobot-backend/api/schemas_users_dashboard_layouts.py"

# The ports a frontend reads; the rest of PortConfig is backend-only (ssot-parity.spec.ts lists why).
MIRRORED_PORTS = (
    "backend",
    "frontend",
    "redis",
    "ollama",
    "vnc",
    "browser",
    "aistack",
    "npu",
    "prometheus",
    "grafana",
    "slm",
)
SLM_PORTS = ("backend", "frontend", "slm", "grafana", "prometheus", "redis", "vnc", "ollama", "npu")
TLS_PORTS = ("redis_tls_port", "backend_tls_port", "frontend_tls_port")  # what the SLM console dials
MIRRORED_CATEGORY_DEFAULTS = ("GENERAL", "SEARCH_MODE_HYBRID")


def _parse(root: Path, rel: str) -> ast.Module:
    return ast.parse((root / rel).read_text(encoding="utf-8"), filename=rel)


def _class(tree: ast.Module, rel: str, name: str) -> ast.ClassDef:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise SystemExit(f"{rel}::{name} not found")


def _members(cls: ast.ClassDef) -> List[Tuple[str, ast.expr]]:
    """``NAME = value`` and ``NAME: T = value`` members of *cls*, in declaration order."""
    found: List[Tuple[str, ast.expr]] = []
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name):
            found.append((stmt.targets[0].id, stmt.value))
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            found.append((stmt.target.id, stmt.value))
    return found


def _literal(node: ast.expr, where: str) -> object:
    try:
        return ast.literal_eval(node)
    except ValueError:
        raise SystemExit(f"{where} is not a literal: {ast.dump(node)}") from None


def _field_default(node: ast.expr) -> ast.expr:
    """The default of ``Field(default=X, ...)`` or ``Field(X, ...)``; *node* itself otherwise."""
    if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Field"):
        return node
    for kw in node.keywords:
        if kw.arg == "default":
            return kw.value
    return node.args[0]


def _named(root: Path, rel: str, cls_name: str, names: Optional[Tuple[str, ...]] = None) -> Dict[str, object]:
    """``{member: literal}`` for *cls_name* (restricted to *names* when given; every one must exist)."""
    nodes = dict(_members(_class(_parse(root, rel), rel, cls_name)))
    missing = [n for n in names or () if n not in nodes]
    if missing:
        raise SystemExit(f"{rel}::{cls_name} lacks {missing}")
    return {n: _literal(_field_default(nodes[n]), f"{rel}::{cls_name}.{n}") for n in names or nodes}


def _ts_str(text: object) -> str:
    if not isinstance(text, str) or "'" in text or "\\" in text:
        raise SystemExit(f"Needs escaping or is not a string, which the renderer does not do: {text!r}")
    return f"'{text}'"


def _ts_object(name: str, values: Dict[str, object], source: str, key_note: str = "") -> str:
    rows = [f"  {k}: {_ts_str(v) if isinstance(v, str) else v}," for k, v in values.items()]
    doc = f"/** Generated from `{source}`{key_note} */"
    return "\n".join([doc, f"export const {name} = {{", *rows, "} as const\n"])


def _ts_tuple(name: str, values: List[str], source: str) -> str:
    rows = [f"  {_ts_str(v)}," for v in values]
    doc = f"/** Generated from `{source}`, in declaration order. */"
    return "\n".join([doc, f"export const {name} = [", *rows, "] as const\n"])


def emit_ports(root: Path, names: Tuple[str, ...] = MIRRORED_PORTS, ts_name: str = "SSOT_PORT_DEFAULTS") -> str:
    ports = _named(root, SSOT_CONFIG, "PortConfig", names)
    return _ts_object(ts_name, ports, f"{SSOT_CONFIG}::PortConfig", " defaults")


def emit_slm_ports(root: Path) -> str:
    return emit_ports(root, SLM_PORTS)


def emit_tls_ports(root: Path) -> str:
    ports = _named(root, SSOT_TLS, "TLSConfig", TLS_PORTS)
    return _ts_object("SSOT_TLS_PORT_DEFAULTS", ports, f"{SSOT_TLS}::TLSConfig", " defaults")


def emit_permission_vocabularies(root: Path) -> str:
    out = []
    for cls, ts_name in (("PermissionMode", "PERMISSION_MODES"), ("PermissionAction", "PERMISSION_ACTIONS")):
        values = [str(v) for v in _named(root, SSOT_CONFIG, cls).values()]
        out.append(_ts_tuple(ts_name, values, f"{SSOT_CONFIG}::{cls}"))
    return "\n".join(out)


def _match_result_value(node: ast.expr, actions: Dict[str, object]) -> str:
    """A MatchResult member's value: a literal, or ``PermissionAction.X.value`` resolved through the enum."""
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "value"
        and isinstance(node.value, ast.Attribute)
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "PermissionAction"
    ):
        if node.value.attr not in actions:
            raise SystemExit(f"{PERMISSION_MATCHER}::MatchResult names unknown PermissionAction.{node.value.attr}")
        return str(actions[node.value.attr])
    return str(_literal(node, f"{PERMISSION_MATCHER}::MatchResult"))


def emit_match_results(root: Path) -> str:
    actions = _named(root, SSOT_CONFIG, "PermissionAction")
    members = _members(_class(_parse(root, PERMISSION_MATCHER), PERMISSION_MATCHER, "MatchResult"))
    values = [_match_result_value(node, actions) for _, node in members]
    return _ts_tuple("MATCH_RESULTS", values, f"{PERMISSION_MATCHER}::MatchResult")


def emit_category_defaults(root: Path) -> str:
    """``CATEGORY_DEFAULTS`` plus ``DEFAULT_FACT_CATEGORY``: the display form of ``GENERAL`` (#21921)."""
    values = _named(root, CATEGORY_DEFAULTS_SRC, "CategoryDefaults", MIRRORED_CATEGORY_DEFAULTS)
    out = [_ts_object("CATEGORY_DEFAULTS", values, f"{CATEGORY_DEFAULTS_SRC}::CategoryDefaults")]
    display = _ts_str(str(values["GENERAL"]).capitalize())
    doc = "/** The display form (capitalised) of `CategoryDefaults.GENERAL`. */"
    out.append(f"{doc}\nexport const DEFAULT_FACT_CATEGORY = {display}\n")
    return "\n".join(out)


def emit_approval_categories(root: Path) -> str:
    values = [str(v) for v in _named(root, TOOL_CATALOGUE, "ApprovalCategory").values()]
    return _ts_tuple("APPROVAL_CATEGORIES", values, f"{TOOL_CATALOGUE}::ApprovalCategory")


def _schema_const(tree: ast.Module, name: str) -> int:
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return int(_literal(node.value, name))  # type: ignore[call-overload]
    raise SystemExit(f"{DASHBOARD_SCHEMA}::{name} not found")


def _bound(tree: ast.Module, cls: str, field: str, kw_name: str) -> int:
    """The ``ge``/``le``/``max_length`` of a pydantic field, resolving a module-constant reference."""
    for stmt in _class(tree, DASHBOARD_SCHEMA, cls).body:
        is_field = isinstance(stmt, ast.AnnAssign) and getattr(stmt.target, "id", "") == field
        if is_field and isinstance(stmt.value, ast.Call):
            for kw in stmt.value.keywords:
                if kw.arg == kw_name:
                    if isinstance(kw.value, ast.Name):
                        return _schema_const(tree, kw.value.id)
                    return int(_literal(kw.value, f"{cls}.{field}.{kw_name}"))  # type: ignore[call-overload]
    raise SystemExit(f"{DASHBOARD_SCHEMA}::{cls}.{field} has no {kw_name}")


def emit_dashboard_limits(root: Path) -> str:
    tree = _parse(root, DASHBOARD_SCHEMA)
    text = _bound(tree, "Dashboard", "name", "max_length")
    if _bound(tree, "DashboardWidget", "title", "max_length") != text:
        raise SystemExit("Dashboard.name and DashboardWidget.title no longer share one text limit")
    limits = {
        "MAX_TEXT": text,
        "MAX_DASHBOARDS": _bound(tree, "DashboardLayout", "dashboards", "max_length"),
        "MAX_WIDGETS": _bound(tree, "Dashboard", "widgets", "max_length"),
        "REFRESH_INTERVAL_MAX": _bound(tree, "DashboardWidget", "refreshInterval", "le"),
        "HEIGHT_MIN": _bound(tree, "DashboardWidget", "height", "ge"),
        "HEIGHT_MAX": _bound(tree, "DashboardWidget", "height", "le"),
    }
    return _ts_object("DASHBOARD_LIMITS", limits, f"{DASHBOARD_SCHEMA} field bounds")


def emit_ssh_port(root: Path) -> str:
    port = _literal(_module_assign(_parse(root, SSOT_SSH), "DEFAULT_SSH_PORT"), "DEFAULT_SSH_PORT")
    doc = f"/** Generated from `{SSOT_SSH}::DEFAULT_SSH_PORT`: where `sshd` listens when a host row names none. */"
    return f"{doc}\nexport const DEFAULT_SSH_PORT = {port}\n"


def emit_budget_alert_threshold(root: Path) -> str:
    node = _module_assign(_parse(root, LLC_BUDGET), "DEFAULT_BUDGET_ALERT_THRESHOLD", LLC_BUDGET)
    value = _literal(node, "DEFAULT_BUDGET_ALERT_THRESHOLD")
    doc = f"/** Generated from `{LLC_BUDGET}::DEFAULT_BUDGET_ALERT_THRESHOLD`: the ratio (0-1) new budgets warn at. */"
    return f"{doc}\nexport const DEFAULT_BUDGET_ALERT_THRESHOLD = {value}\n"


def _module_assign(tree: ast.Module, name: str, rel: str = SSOT_SSH) -> ast.expr:
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return node.value
    raise SystemExit(f"{rel}::{name} not found")


Emitter = Callable[[Path], str]


class Output(NamedTuple):
    path: str  # from the repo root
    emitters: Tuple[Emitter, ...]
    header: str = HEADER


OUTPUTS: Tuple[Output, ...] = (
    Output(
        "autobot-frontend/src/types/_generated/ssotConstants.ts",
        (
            emit_ports,
            emit_permission_vocabularies,
            emit_match_results,
            emit_category_defaults,
            emit_dashboard_limits,
            emit_budget_alert_threshold,
        ),
    ),
    Output(
        "autobot-slm-frontend/src/types/_generated/ssotConstants.ts",
        (emit_slm_ports, emit_tls_ports, emit_approval_categories),
    ),
    Output("libs/autobot-ui/src/utils/sshPort.ts", (emit_ssh_port,)),
)


def render_outputs(root: Path) -> Dict[str, str]:
    """``{repo-relative path: full file text}`` for every constants output."""
    return {o.path: "\n".join([o.header, *(emit(root) for emit in o.emitters)]) for o in OUTPUTS}
