// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #20521: the requester id is the verified `user:<id>` and is always shown; a label the request carried
// is shown beside it, as a name the request gave itself.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => ({ params: { companyId: 'c1' } }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn() }) }))
vi.mock('@/services/LiveEventService', () => ({
  default: { subscribe: vi.fn(() => vi.fn()), onResync: vi.fn(() => vi.fn()) },
}))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import ApprovalsInbox from '../ApprovalsInbox.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const USER_REQUESTER = 'user:3f2b8c1e-6a4d-4e0b-9c57-1d2e8a7b4f60'

const row = (id: string, payload: Record<string, unknown>) => ({
  id,
  company_id: 'c1',
  type: 'strategy',
  status: 'pending',
  payload,
  requested_by_agent_id: USER_REQUESTER,
  decided_by_agent_id: null,
  created_at: '2026-11-21T10:00:00Z',
})

async function mountInbox(rows: unknown[]) {
  setActivePinia(createPinia())
  // Other mounted parts (the waiting-for-you panel's store) read through the same client; only the inbox's own
  // request answers rows, and every other read answers empty whatever its argument.
  get.mockImplementation((url: unknown) =>
    Promise.resolve(typeof url === 'string' && url.includes('/api/llc/approvals') ? rows : []),
  )
  const wrapper = mount(ApprovalsInbox, { global: { plugins: [i18n], stubs: { StuckFileCleanupPanel: true } } })
  await flushPromises()
  expect(get).toHaveBeenCalledWith(expect.stringContaining('/api/llc/approvals?company_id=c1'))
  return wrapper
}

beforeEach(() => { get.mockReset() })

describe('ApprovalsInbox requester (#20521)', () => {
  it('shows the request label beside the requester id', async () => {
    const wrapper = await mountInbox([row('a1', { requested_label: 'data_hygiene_console' })])
    const text = wrapper.text()
    const named = en.approvals.requester.named.replace('{id}', USER_REQUESTER).replace('{name}', 'data_hygiene_console')
    expect(text).toContain(en.llc.approvals.requestedBy.replace('{id}', named))
  })

  it('keeps showing the requester id when there is no label', async () => {
    const wrapper = await mountInbox([row('a2', {})])
    expect(wrapper.text()).toContain(en.llc.approvals.requestedBy.replace('{id}', USER_REQUESTER))
  })

  it('searches the shown requester without regard to case, and keeps its original case on screen', async () => {
    const wrapper = await mountInbox([
      row('a3', { requested_label: 'Data_Hygiene_Console' }),
      row('a4', { requested_label: 'someone else' }),
    ])
    await wrapper.get('.filter-search').setValue('DATA_hygiene')
    const text = wrapper.text()
    expect(text).toContain('Data_Hygiene_Console')
    expect(text).not.toContain('someone else')
  })
})
