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
  slm: 8000,
  grafana: 3000,
  prometheus: 9090,
  redis: 6379,
  vnc: 6080,
  ollama: 11434,
  npu: 8081,
} as const

/** Generated from `autobot_shared/ssot_tls.py::TLSConfig` defaults */
export const SSOT_TLS_PORT_DEFAULTS = {
  redis_tls_port: 6380,
  backend_tls_port: 8443,
  frontend_tls_port: 443,
} as const

/** Generated from `autobot_shared/tool_catalogue.py::ApprovalCategory`, in declaration order. */
export const APPROVAL_CATEGORIES = [
  'pushing commits',
  'publishing',
  'destructive operations',
  'rotating credentials',
  'sending externally',
  'writing files',
  'executing code',
  'deploying infrastructure',
  'discarding local changes',
  'writing data',
  'browser actions',
  'delegating work',
  'desktop control',
] as const
