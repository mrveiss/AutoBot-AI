// Copyright (c) 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { DEFAULT_BUDGET_ALERT_THRESHOLD } from '@/types/_generated/ssotConstants'

/**
 * The alert threshold a new budget form starts at, in percent:
 * the generated backend default (0-1) x 100 (#22824).
 */
export const DEFAULT_ALERT_THRESHOLD_PCT = Math.round(DEFAULT_BUDGET_ALERT_THRESHOLD * 100)

/**
 * The least a token limit may be on a write.
 * Mirrors `TOKEN_LIMIT_MIN` (autobot-backend/llc/models/budget.py, #20930).
 */
export const TOKEN_LIMIT_MIN = 1

/** The cost dashboard's budget settings form, as far as the limit request is concerned. */
export interface BudgetLimitForm {
  budget_mode: 'dollars' | 'tokens'
  budget_limit: number
  /**
   * null (or an emptied field) is dropped by the backend (the stored limit is
   * unchanged, not removed); a typed value must be >= TOKEN_LIMIT_MIN.
   */
  token_limit: number | null | ''
  alert_threshold_pct: number
}

/** The budget settings form before a budget is opened: dollars mode, no limits, the shared alert default. */
export function defaultBudgetForm(): BudgetLimitForm {
  const alert_threshold_pct = DEFAULT_ALERT_THRESHOLD_PCT
  return { budget_mode: 'dollars', budget_limit: 0, token_limit: null, alert_threshold_pct }
}

/** The PATCH /budget/{agent}/limit body: the mode, the one limit that mode uses, and the alert threshold. */
export function limitPatchBody(form: BudgetLimitForm): Record<string, unknown> {
  const body: Record<string, unknown> = {
    budget_mode: form.budget_mode,
    alert_threshold: form.alert_threshold_pct / 100,
  }
  if (form.budget_mode === 'dollars') {
    body.budget_limit = form.budget_limit.toFixed(2)
  } else {
    body.token_limit = form.token_limit === '' ? null : form.token_limit
  }
  return body
}

/** Whether the form's token limit is a value the backend refuses (a typed value below TOKEN_LIMIT_MIN). */
export function tokenLimitInvalid(form: BudgetLimitForm): boolean {
  if (form.budget_mode !== 'tokens') return false
  const v = form.token_limit
  return v !== null && v !== '' && !(v >= TOKEN_LIMIT_MIN)
}

/** Gauge percent for a token limit: a stored limit <= 0 BLOCKS the agent (`token_limit_blocks`, #20930), so 100. */
export function tokenLimitPct(spent: number, limit: number): number {
  return limit <= 0 ? 100 : (spent / limit) * 100
}

/** The i18n key for the token-limit hint: only a budget SAVED in token mode with a stored 0 gets the
 * legacy-zero explanation (#21312); a dollar-mode budget ignores its token limit, so it is not blocked. */
export function limitHintKey(saved: { budget_mode?: string; token_limit?: number | null } | null | undefined): string {
  const blockedByZero = saved?.budget_mode === 'tokens' && saved.token_limit === 0
  return blockedByZero ? 'llc.cost.tokenLimitZeroHint' : 'llc.cost.tokenLimitHint'
}
