// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #14852, #14847: a tool's own view: what it reads, who edits it, and what a late or failed answer does.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const put = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, put }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

import ToolDetailDrawer from '../ToolDetailDrawer.vue'

const ENTRY = { name: 'crm', description: 'Customers', tags: ['sales'], url: null, logo_url: null, role_count: 1 }
const USAGE = {
  role_ids: ['r1'],
  workflow_ids: ['wf-a', 'wf-b'],
  required_by: [{ role_id: 'r1', workflow_id: 'wf-a' }],
  not_measured: [{ role_id: 'r1', workflow_id: 'wf-b' }],
}

function serve({ canManage = true, entry = ENTRY as Record<string, unknown> } = {}): void {
  get.mockImplementation(async (url: string) => {
    if (url.endsWith('/members')) {
      const standing = { viewer_can_manage: canManage, viewer_is_company_admin: canManage }
      return { members: [], viewer_grantable_roles: [], ...standing }
    }
    if (url.endsWith('/usage')) return USAGE
    if (url.startsWith('/api/llc/roles/')) return [{ id: 'r1', name: 'Head of Sales' }]
    return [entry, { ...ENTRY, name: 'mail', description: 'Mail' }]
  })
}

async function mountDrawer(toolName = 'crm') {
  const wrapper = mount(ToolDetailDrawer, {
    props: { companyId: 'c1', toolName },
    global: { plugins: [i18n], stubs: { Teleport: true } },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}
const amount = (w: Awaited<ReturnType<typeof mountDrawer>>) => w.get('[data-testid="tool-cost-amount"] input')

describe('ToolDetailDrawer', () => {
  beforeEach(() => {
    get.mockReset()
    put.mockReset()
  })

  it('shows the roles by name, which workflows need the tool, and no price as "not recorded"', async () => {
    serve()
    const w = await mountDrawer()

    expect(w.get('[data-testid="tool-detail-roles"]').text()).toBe('Head of Sales')
    const rows = w.findAll('[data-testid="tool-detail-workflows"] li').map((li) => li.text())
    expect(rows[0]).toContain(en.llc.toolScreens.needsIt)
    expect(rows[1]).toContain(en.llc.toolScreens.notMeasured)
    expect(w.get('[data-testid="tool-detail-price"]').text()).toContain(en.llc.toolScreens.notRecorded)
    w.unmount()
  })

  it('offers the cost form only to those who manage the company', async () => {
    serve({ canManage: false })
    const w = await mountDrawer()

    expect(w.find('[data-testid="tool-detail"]').exists()).toBe(true)
    expect(w.find('[data-testid="tool-cost-form"]').exists()).toBe(false)
    w.unmount()
  })

  it('loads a logo only from our own origin', async () => {
    serve({ entry: { ...ENTRY, logo_url: 'https://elsewhere.example/logo.png' } })
    const remote = await mountDrawer()
    expect(remote.find('[data-testid="tool-detail-logo"]').exists()).toBe(false)
    remote.unmount()

    serve({ entry: { ...ENTRY, logo_url: '/logos/crm.png' } })
    const own = await mountDrawer()
    expect(own.get('[data-testid="tool-detail-logo"]').attributes('src')).toBe('/logos/crm.png')
    own.unmount()
  })

  it('sends only what changed', async () => {
    serve({ entry: { ...ENTRY, cost: { amount: '12.50', currency: 'EUR', period: 'month', seats: null } } })
    put.mockResolvedValue({ ...ENTRY })
    const w = await mountDrawer()

    await w.get('[data-testid="tool-cost-renewal"] input').setValue('2027-03-01')
    await w.get('[data-testid="tool-cost-form"]').trigger('submit')
    await flushPromises()

    expect(put).toHaveBeenCalledWith('/api/llc/tools/c1/crm', { renewal_date: '2027-03-01' })
    w.unmount()
  })

  it('keeps what was typed and shows why when a save is refused', async () => {
    serve({ entry: { ...ENTRY, cost: { amount: '12.50', currency: 'EUR', period: 'month', seats: null } } })
    put.mockRejectedValue(new Error('HTTP 400: a cost amount has at most 2 decimal places'))
    const w = await mountDrawer()

    await amount(w).setValue('1.234')
    await w.get('[data-testid="tool-cost-form"]').trigger('submit')
    await flushPromises()

    expect((amount(w).element as HTMLInputElement).value).toBe('1.234')
    expect(w.get('[data-testid="tool-cost-error"]').text()).toContain('decimal places')
    w.unmount()
  })

  it('shows a failed read with a Retry that reads again', async () => {
    serve()
    get.mockImplementationOnce(async () => {
      throw new Error('HTTP 503: down')
    })
    const w = await mountDrawer()
    expect(w.find('[data-testid="tool-detail-failed"]').exists()).toBe(true)

    await w.get('[data-testid="tool-detail-retry"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="tool-detail"]').exists()).toBe(true)
    w.unmount()
  })

  it('does not let a late answer for the previous tool replace the current one', async () => {
    serve()
    const answer = get.getMockImplementation()!
    let release!: () => void
    const held = new Promise<void>((resolve) => (release = resolve))
    get.mockImplementation(async (url: string) => {
      if (url.includes('/crm/usage')) await held
      return answer(url)
    })
    const w = await mountDrawer('crm')

    await w.setProps({ toolName: 'mail' })
    await flushPromises()
    release()
    await flushPromises()

    expect(w.get('[data-testid="tool-detail"]').text()).toContain('Mail')
    expect(w.get('[data-testid="tool-detail"]').text()).not.toContain('Customers')
    w.unmount()
  })
})
