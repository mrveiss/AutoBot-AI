// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #12707: "Nothing waiting for your review" may only follow an answer with no rows. A failed load
// says so and offers Retry.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('vue-router', () => ({ useRoute: () => ({ params: { companyId: 'c1' } }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ currentUser: { id: 'u1' } }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/components/llc/LlcBreadcrumb.vue', () => ({ default: { template: '<nav />' } }))
vi.mock('../WorkItemDetail.vue', () => ({ default: { template: '<div />' } }))

import ReviewInboxView from '../ReviewInboxView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const ERROR = '[data-testid="reviews-load-error"]'
const EMPTY = '[data-testid="reviews-empty"]'

async function show() {
  const wrapper = mount(ReviewInboxView, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('ReviewInboxView states (#12707)', () => {
  beforeEach(() => { get.mockReset() })

  it('says that the load failed, and Retry loads the queue again', async () => {
    get.mockRejectedValueOnce(new Error('HTTP 503'))
    const wrapper = await show()
    expect(wrapper.find(ERROR).text()).toContain(en.llc.reviewInbox.loadFailed)
    expect(wrapper.text()).not.toContain(en.nav.llcReviewInboxEmpty)
    expect(wrapper.find('.inbox-count').exists()).toBe(false)

    get.mockResolvedValue([{ id: 'w1', identifier: 'ACME-1', title: 'Check the draft', type: 'task', status: 'in_review' }])
    await wrapper.find(`${ERROR} button`).trigger('click')
    await flushPromises()
    expect(wrapper.find(ERROR).exists()).toBe(false)
    expect(wrapper.text()).toContain('Check the draft')
  })

  it('shows the empty state after an answer with no rows', async () => {
    get.mockResolvedValue([])
    const wrapper = await show()
    expect(wrapper.find(EMPTY).text()).toContain(en.nav.llcReviewInboxEmpty)
    expect(wrapper.find(ERROR).exists()).toBe(false)
  })
})
