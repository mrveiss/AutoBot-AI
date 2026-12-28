// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22824: the budget form's default alert threshold is the generated backend default, not a second literal.

import { describe, it, expect } from 'vitest'
import { DEFAULT_BUDGET_ALERT_THRESHOLD } from '@/types/_generated/ssotConstants'
import { DEFAULT_ALERT_THRESHOLD_PCT, defaultBudgetForm, limitPatchBody } from '../budgetLimitRequest'

describe('default alert threshold', () => {
  it('is the generated ratio in percent form', () => {
    expect(DEFAULT_ALERT_THRESHOLD_PCT).toBe(Math.round(DEFAULT_BUDGET_ALERT_THRESHOLD * 100))
  })

  it('seeds the settings form', () => {
    expect(defaultBudgetForm().alert_threshold_pct).toBe(DEFAULT_ALERT_THRESHOLD_PCT)
  })

  it('round-trips to the generated ratio in the request body', () => {
    const body = limitPatchBody({
      budget_mode: 'dollars',
      budget_limit: 1,
      token_limit: null,
      alert_threshold_pct: DEFAULT_ALERT_THRESHOLD_PCT,
    })
    expect(body.alert_threshold).toBeCloseTo(DEFAULT_BUDGET_ALERT_THRESHOLD)
  })
})
