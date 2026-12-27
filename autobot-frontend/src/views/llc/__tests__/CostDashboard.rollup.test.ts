// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #14599: nothing totalled what the canvas maps. These guard the property that
// makes such a total safe to read — coverage is reported beside it, so a
// partial figure can never be mistaken for a complete one.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
vi.mock('@/plugins/api', () => ({
  useApiClient: () => ({ get, post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() }),
}))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'c1' }, query: {} }),
  useRouter: () => ({ push: vi.fn() }),
}))

import CostDashboard from '../CostDashboard.vue'

const PARTIAL = {
  key: 'r1', label: 'Head of Sales', per_month: '600.000000',
  costed: 1, not_costable: 1, total_steps: 2, is_complete: false, currencies: ['EUR'],
}
const COMPLETE = {
  key: 'r2', label: 'SRE', per_month: '120.000000',
  costed: 2, not_costable: 0, total_steps: 2, is_complete: true, currencies: ['EUR'],
}
// #20123: the backend returns no total when the bucket spans currencies; each
// currency's amount is what is shown.
const MIXED = {
  key: 'r3', label: 'Triage', per_month: null,
  per_currency: [
    { currency: 'EUR', per_month: '300.000000' },
    { currency: 'USD', per_month: '500.000000' },
  ],
  is_mixed_currency: true,
  costed: 2, not_costable: 0, total_steps: 2, is_complete: true, currencies: ['EUR', 'USD'],
}

function respond(rollup: unknown): void {
  get.mockImplementation((url: string) => {
    if (String(url).includes('/step-rollup')) {
      if (rollup === 'reject') return Promise.reject(new Error('HTTP 503: upstream'))
      return Promise.resolve(rollup)
    }
    if (String(url).includes('/cost-events')) return Promise.resolve([])
    if (String(url).includes('/budget')) return Promise.resolve([])
    return Promise.resolve([])
  })
}

// #14860: one shared instance for the whole file. A fresh createI18n per
// mount re-ingested the ~400KB message bundle every time; nothing here
// mutates the instance, so building it once is enough.
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountDashboard() {
  const wrapper = mount(CostDashboard, {
    global: { plugins: [i18n], stubs: { BaseModal: true, BaseButton: true, Icon: true } },
  })
  await flushPromises()
  return wrapper
}

describe('step rollup on the cost dashboard (#14599)', () => {
  beforeEach(() => { get.mockReset() })

  it('states coverage beside a partial total, never the total alone', async () => {
    respond({ by_role: [PARTIAL], by_tool: [] })
    const wrapper = await mountDashboard()

    const coverage = wrapper.find('[data-testid="rollup-coverage-role-r1"]')
    expect(coverage.exists()).toBe(true)
    expect(coverage.text()).toBe('1 of 2 steps costed')
    // The figure is shown too — this is a partial answer, not a refusal.
    expect(wrapper.find('[data-testid="step-rollup"]').text()).toContain('600.000000')
  })

  it('distinguishes a complete bucket from a partial one', async () => {
    // The pair is the point: if the distinction were dropped, one of these two
    // assertions would still pass, so neither alone is evidence.
    respond({ by_role: [PARTIAL, COMPLETE], by_tool: [] })
    const wrapper = await mountDashboard()

    expect(wrapper.find('[data-testid="rollup-coverage-role-r2"]').text()).toBe('All steps costed')
    expect(wrapper.find('[data-testid="rollup-coverage-role-r1"]').text()).not.toBe('All steps costed')
  })

  it('says the totals could not be loaded, not that nothing is mapped', async () => {
    respond('reject')
    const wrapper = await mountDashboard()

    expect(wrapper.find('[data-testid="step-rollup-unavailable"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="step-rollup-empty"]').exists()).toBe(false)
  })

  it('says nothing is mapped when the server answers with nothing', async () => {
    respond({ by_role: [], by_tool: [] })
    const wrapper = await mountDashboard()

    expect(wrapper.find('[data-testid="step-rollup-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="step-rollup-unavailable"]').exists()).toBe(false)
  })

  // NOTE: there is deliberately no test here for the `Array.isArray` guard on
  // the rollup payload. Removing that guard does not change anything this
  // harness can observe — a malformed payload renders the same empty section
  // either way — so a test for it would pass with the guard deleted and would
  // be evidence of nothing. The guard stays because it is cheap and because
  // this exact failure took a view down twice (#13617, #14598); it is honest
  // to record that it is unproven rather than to assert coverage it lacks.

  it('lists each currency of a mixed bucket and states no single total (#20123)', async () => {
    respond({ by_role: [MIXED], by_tool: [] })
    const wrapper = await mountDashboard()

    const amounts = wrapper.find('[data-testid="step-rollup-role"]').find('tbody td.num-cell')
    expect(amounts.text()).toContain('300.000000 EUR')
    expect(amounts.text()).toContain('500.000000 USD')
    // No total, and no joined currency list standing in for one.
    expect(amounts.text()).not.toContain('800')
    expect(amounts.text()).not.toContain('EUR / USD')
    expect(amounts.text()).not.toContain('null')
  })

  it('renders a single-currency bucket as one figure with its currency', async () => {
    respond({ by_role: [COMPLETE], by_tool: [] })
    const wrapper = await mountDashboard()

    const amounts = wrapper.find('[data-testid="step-rollup-role"]').find('tbody td.num-cell')
    expect(amounts.text()).toBe('120.000000 EUR')
  })

  it('explains why tool totals do not add up to role totals', async () => {
    respond({ by_role: [PARTIAL], by_tool: [{ ...PARTIAL, key: 'crm', label: 'crm' }] })
    const wrapper = await mountDashboard()

    expect(wrapper.find('[data-testid="step-rollup-tool-note"]').text()).toBe(en.llc.cost.stepRollupToolNote)
  })
})

describe('the daily bars', () => {
  beforeEach(() => { get.mockReset() })

  it('draws thirty days, and no bar for a date that is not one of them (#21933)', async () => {
    const event = { id: 'e1', cost: 5, created_at: 'toString' }
    get.mockImplementation((url: string) => Promise.resolve(String(url).includes('/cost-events') ? [event] : []))
    const bars = (await mountDashboard()).findAll('[data-testid="cost-bar-chart"] .bar-col')
    expect(bars).toHaveLength(30)
    expect(bars.every((bar) => bar.attributes('title')!.endsWith('$0.0000'))).toBe(true)
  })
})
