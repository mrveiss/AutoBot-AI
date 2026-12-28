// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #12707: nothing waiting, nothing matching the filter, and a failed load are three different
// messages. A failed load must never read as "No approvals waiting".

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const push = vi.fn()

vi.mock('vue-router', () => ({ useRoute: () => ({ params: { companyId: 'c1' } }), useRouter: () => ({ push }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import ApprovalsInbox from '../ApprovalsInbox.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const ROW = {
  id: 'a1', type: 'hire_agent', status: 'pending', requested_by_agent_id: 'agent-1', decided_by_agent_id: null,
  payload: {}, created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z', decided_at: null,
}

async function show(approvals: () => Promise<unknown>) {
  setActivePinia(createPinia())
  get.mockImplementation((url: unknown) =>
    typeof url === 'string' && url.includes('/api/llc/approvals') ? approvals() : Promise.resolve([]),
  )
  const wrapper = mount(ApprovalsInbox, {
    global: { plugins: [i18n], stubs: { StuckFileCleanupPanel: true, WaitingForYou: true } },
  })
  await flushPromises()
  return { wrapper, has: (id: string) => wrapper.find(`[data-testid="${id}"]`).exists() }
}

describe('ApprovalsInbox states (#12707)', () => {
  beforeEach(() => { get.mockReset(); push.mockReset() })

  it('nothing waiting: says so and links to the activity feed', async () => {
    const { wrapper, has } = await show(() => Promise.resolve([]))
    expect(wrapper.get('[data-testid="approvals-pending-empty"]').text()).toContain(en.llc.approvals.noPending)
    expect(has('approvals-load-error')).toBe(false)
    await wrapper.get('[data-testid="empty-action"]').trigger('click')
    expect(push).toHaveBeenCalledWith({ name: 'llc-activity', params: { companyId: 'c1' } })
    wrapper.unmount()
  })

  it('a filter that hides every request does not say that nothing is waiting', async () => {
    const { wrapper, has } = await show(() => Promise.resolve([ROW]))
    await wrapper.get('input.filter-search').setValue('no such request')
    expect(has('approvals-pending-no-match')).toBe(true)
    expect(has('approvals-pending-empty')).toBe(false)
    wrapper.unmount()
  })

  it('a failed load shows the error, not an empty inbox, and Retry clears it', async () => {
    let fail = true
    const { wrapper, has } = await show(() => (fail ? Promise.reject(new Error('503')) : Promise.resolve([])))
    expect(has('approvals-load-error')).toBe(true)
    expect(has('approvals-pending-empty')).toBe(false)
    fail = false
    await wrapper.get('[data-testid="approvals-load-error"] button').trigger('click')
    await flushPromises()
    expect(has('approvals-load-error')).toBe(false)
    expect(has('approvals-pending-empty')).toBe(true)
    wrapper.unmount()
  })
})
