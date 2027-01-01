// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #14847: labour and tools separately, what is not recorded named, and no currencies added together.

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

import StepRollupSplit from '../cost/StepRollupSplit.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const recorded = (...amounts: [string, string][]) => ({
  per_currency: amounts.map(([per_month, currency]) => ({ per_month, currency })),
  costed: amounts.length,
  not_recorded: 0,
  coverage: 'complete',
})
const none = { per_currency: [], costed: 0, not_recorded: 2, coverage: 'not_recorded' }

function split(labour: object, tools: object, total: object) {
  const totals = { labour, tools: { ...tools, items: [] }, total }
  const wrapper = mount(StepRollupSplit, {
    props: { failed: false, byRole: [], byTool: [], totals: totals as never },
    global: { plugins: [i18n] },
  })
  const text = (key: string) => wrapper.get(`[data-testid="rollup-total-${key}"]`).text()
  return { wrapper, text }
}

describe('StepRollupSplit', () => {
  it('says tool cost is not recorded beside a labour figure, never 0', () => {
    const { wrapper, text } = split(recorded(['600.00', 'EUR']), none, {
      per_currency: [{ per_month: '600.00', currency: 'EUR' }], coverage: 'partial', missing: ['tools'],
    })

    expect(text('labour')).toContain('600.00 EUR per month')
    expect(text('tools')).toContain(en.llc.toolScreens.notRecorded)
    expect(text('tools')).not.toMatch(/\b0\b/)
    expect(wrapper.get('[data-testid="rollup-missing"]').text()).toBe(en.llc.toolScreens.halfMissing.tools)
  })

  it('says labour is not recorded when only tools are', () => {
    const { wrapper, text } = split(none, recorded(['40.00', 'EUR']), {
      per_currency: [{ per_month: '40.00', currency: 'EUR' }], coverage: 'partial', missing: ['labour'],
    })

    expect(text('labour')).toContain(en.llc.toolScreens.notRecorded)
    expect(wrapper.get('[data-testid="rollup-missing"]').text()).toBe(en.llc.toolScreens.halfMissing.labour)
  })

  it('says it is loading, not that nothing is mapped, while an answer is awaited', () => {
    const wrapper = mount(StepRollupSplit, {
      props: { failed: false, loading: true, byRole: [], byTool: [], totals: null },
      global: { plugins: [i18n] },
    })

    expect(wrapper.find('[data-testid="step-rollup-loading"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="step-rollup-empty"]').exists()).toBe(false)
  })

  it('lists two currencies side by side', () => {
    const { text } = split(recorded(['600.00', 'EUR']), recorded(['40.00', 'USD']), {
      per_currency: [{ per_month: '600.00', currency: 'EUR' }, { per_month: '40.00', currency: 'USD' }],
      coverage: 'complete', missing: [],
    })

    expect(text('total')).toContain('600.00 EUR')
    expect(text('total')).toContain('40.00 USD')
    expect(text('total')).not.toContain('640')
  })

  it('shows no figure at all when nothing is recorded', () => {
    const { text } = split(none, none, { per_currency: [], coverage: 'not_recorded', missing: ['labour', 'tools'] })

    expect(text('total')).toContain(en.llc.toolScreens.notRecorded)
    expect(text('total')).not.toMatch(/\d/)
  })
})
