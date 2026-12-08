// Copyright 2025-2026 mrveiss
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

/** Generated from `autobot_shared/ssot_config.py::PortConfig` defaults */
export const SSOT_PORT_DEFAULTS = {
  backend: 8001,
  frontend: 5173,
  redis: 6379,
  ollama: 11434,
  vnc: 6080,
  browser: 9001,
  aistack: 8080,
  npu: 8081,
  prometheus: 9090,
  grafana: 3000,
  slm: 8000,
} as const

/** Generated from `autobot_shared/ssot_config.py::PermissionMode`, in declaration order. */
export const PERMISSION_MODES = [
  'default',
  'acceptEdits',
  'plan',
  'dontAsk',
  'bypassPermissions',
] as const

/** Generated from `autobot_shared/ssot_config.py::PermissionAction`, in declaration order. */
export const PERMISSION_ACTIONS = [
  'allow',
  'ask',
  'deny',
] as const

/** Generated from `autobot-backend/services/permission_matcher.py::MatchResult`, in declaration order. */
export const MATCH_RESULTS = [
  'allow',
  'ask',
  'deny',
  'default',
] as const

/** Generated from `autobot_shared/category_defaults.py::CategoryDefaults` */
export const CATEGORY_DEFAULTS = {
  GENERAL: 'general',
  SEARCH_MODE_HYBRID: 'hybrid',
} as const

/** The display form (capitalised) of `CategoryDefaults.GENERAL`. */
export const DEFAULT_FACT_CATEGORY = 'General'

/** Generated from `autobot-backend/api/schemas_users_dashboard_layouts.py field bounds` */
export const DASHBOARD_LIMITS = {
  MAX_TEXT: 120,
  MAX_DASHBOARDS: 16,
  MAX_WIDGETS: 48,
  REFRESH_INTERVAL_MAX: 86400000,
  HEIGHT_MIN: 160,
  HEIGHT_MAX: 960,
} as const

/** Generated from `autobot-backend/llc/models/budget.py::DEFAULT_BUDGET_ALERT_THRESHOLD`: the ratio (0-1) new budgets warn at. */
export const DEFAULT_BUDGET_ALERT_THRESHOLD = 0.8
