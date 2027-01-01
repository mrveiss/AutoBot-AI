// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23882: the quick approve names the version of the listed row and never approves a changed one.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { defineComponent, h } from 'vue'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const http = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), delete: vi.fn() }))
const llc = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: http }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => llc }))
vi.mock('@/composables/llc/useLlcCompanyContext', () => ({ useLlcCompanyContext: () => ({ resolveCompanyId: async () => 'c1' }) }))
const subscribe = vi.hoisted(() => vi.fn())
vi.mock('@/composables/useEventBus', () => ({ useEventBus: () => ({ subscribe }) }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: async () => true }) }))
import CompanyDashboard from '../CompanyDashboard.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', missingWarn: false, messages: { en } })
const Widget = defineComponent({
  name: 'CompanyDashboardWidget',
  props: ['type', 'data', 'changedIds', 'approvingIds'],
  emits: ['approve', 'review'],
  render: () => h('div'),
})
// The real grid renders each widget through this slot.
const Grid = defineComponent({
  name: 'DashboardGrid',
  setup: (_props, { slots }) => () => h('div', slots.widget?.({ widget: { type: 'company-approvals' } })),
})
const ROW = {
  id: 'a1', type: 'strategy', status: 'pending', requested_by_agent_id: 'agent-1', payload: { title: 'First' },
  created_at: '2026-12-01T00:00:00Z', content_version: 'v1',
}

async function show() {
  const wrapper = mount(CompanyDashboard, { global: { plugins: [i18n], stubs: { DashboardGrid: Grid, CompanyDashboardWidget: Widget } } })
  await flushPromises()
  const widget = () => wrapper.findComponent(Widget)
  const approve = async () => {
    widget().vm.$emit('approve', 'a1')
    await flushPromises()
  }
  return { wrapper, widget, approve }
}

beforeEach(() => {
  http.get.mockReset().mockResolvedValue({ data: { layout: { dashboards: [], activeId: null } } })
  llc.post.mockReset().mockResolvedValue({})
  llc.get.mockReset().mockImplementation(async (url: string) => {
    if (url.includes('/activity')) return { items: [] }
    return url.includes('/api/llc/approvals') ? [ROW] : []
  })
})

describe('CompanyDashboard quick approve (#23882)', () => {
  it('sends the version of the listed row', async () => {
    const { approve } = await show()
    await approve()
    expect(llc.post).toHaveBeenCalledWith('/api/llc/approvals/a1/decide', { decision: 'approved', content_version: 'v1' })
  })

  it('sends one decision while the first is still on its way', async () => {
    llc.post.mockReturnValue(new Promise(() => {}))
    const { widget, approve } = await show()
    await approve()
    await approve()
    expect(llc.post).toHaveBeenCalledTimes(1)
    expect(widget().props('approvingIds')).toEqual(['a1'])
  })

  it('a changed request is redrawn, marked, and not approved again', async () => {
    const current = { ...ROW, payload: { title: 'Second' }, content_version: 'v2' }
    llc.post.mockRejectedValue(new HttpError(409, 'changed', { detail: { message: 'm', content_version: 'v2', approval: current } }))
    const { widget, approve } = await show()
    await approve()
    expect(widget().props('data').approvals[0].title).toBe('Second')
    expect(widget().props('changedIds')).toEqual(['a1'])
    expect(llc.post).toHaveBeenCalledTimes(1)
  })

  it('a decision that needed a version says to reload the page', async () => {
    llc.post.mockRejectedValue(new HttpError(409, 'reload', { detail: { message: 'm' } }))
    const { wrapper, approve } = await show()
    await approve()
    expect(wrapper.get('[data-testid="approval-reload"]').text()).toContain(en.approvals.version.reload)
    expect(llc.post).toHaveBeenCalledTimes(1)
  })
})

describe('CompanyDashboard after lost events (#24556)', () => {
  it('reads the dashboard again on a resync', async () => {
    subscribe.mockReset()
    await show()
    llc.get.mockClear()

    const [channel, , onResync] = subscribe.mock.calls[0] as [string, unknown, () => void]
    onResync()
    await flushPromises()

    expect(channel).toBe('company:c1')
    expect(llc.get).toHaveBeenCalledWith('/api/llc/approvals?company_id=c1')
  })
})
