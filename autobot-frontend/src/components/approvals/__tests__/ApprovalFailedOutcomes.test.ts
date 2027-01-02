// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24664: an approval that did not complete is shown to the person who approved it, from the server.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn() }) }))
vi.mock('@/services/LiveEventService', () => ({ default: { subscribe: () => vi.fn(), onResync: () => vi.fn() } }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import ApprovalFailedOutcomes from '../ApprovalFailedOutcomes.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function show() {
  const wrapper = mount(ApprovalFailedOutcomes, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  get.mockReset()
})

describe('ApprovalFailedOutcomes (#24664)', () => {
  it('lists the approvals that did not complete and opens one to say what happened', async () => {
    get.mockResolvedValue([{ approval_id: 'a1', title: 'Copy the store', decided_at: null, outcome: 'incomplete' }])
    const wrapper = await show()
    expect(get).toHaveBeenCalledWith('/api/approval-gates/failed-outcomes')
    expect(wrapper.get('[data-testid="failed-outcomes"]').text()).toContain(en.approvals.outcomes.title)
    expect(wrapper.find('[data-testid="outcome-reason"]').exists()).toBe(false)
    const row = wrapper.findAll('button').find((b) => b.text() === 'Copy the store')!
    await row.trigger('click')
    expect(wrapper.get('[data-testid="outcome-reason"]').text()).toBe(en.approvals.outcomes.reasons.incomplete)
    expect(row.attributes('aria-expanded')).toBe('true')
  })

  it('shows nothing when every approval completed', async () => {
    get.mockResolvedValue([])
    expect((await show()).find('[data-testid="failed-outcomes"]').exists()).toBe(false)
  })
})
