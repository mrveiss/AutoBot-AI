// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #12707: a backlog without any item offers to create one; a filter without a match says that nothing matches.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'c1' } }),
  useRouter: () => ({ push: vi.fn() }),
}))

import BacklogCreateModal from '@/components/llc/BacklogCreateModal.vue'
import BacklogView from '../BacklogView.vue'

const PROJECTS = [{ id: 'p1', name: 'First', lifecycle_state: 'active' }]
const ITEM = { id: 'w1', identifier: 'W-1', title: 'Write it down', type: 'task', status: 'backlog', priority: 'low' }
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountView(items: unknown[]) {
  get.mockImplementation((url: string) => Promise.resolve(url.includes('/projects') ? PROJECTS : { items }))
  const wrapper = mount(BacklogView, {
    global: { plugins: [i18n], stubs: { LlcBreadcrumb: true, 'router-link': true, BacklogHierarchyPanel: true } },
  })
  await flushPromises()
  return wrapper
}

describe('BacklogView without rows (#12707)', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('offers the one create button in an empty backlog', async () => {
    const wrapper = await mountView([])
    const empty = wrapper.get('[data-testid="backlog-empty"]')

    expect(empty.text()).toContain(en.llc.backlog.empty)
    expect(wrapper.text()).not.toContain(en.llc.backlog.noMatch)
    expect(wrapper.find('.header-actions .btn-primary').exists()).toBe(false)

    await empty.get('[data-testid="empty-action"]').trigger('click')
    expect(wrapper.findComponent(BacklogCreateModal).props('modelValue')).toBe(true)
  })

  it('says that nothing matches when a filter leaves no row', async () => {
    const wrapper = await mountView([ITEM])
    await wrapper.get('.filter-search').setValue('something else')

    expect(wrapper.text()).toContain(en.llc.backlog.noMatch)
    expect(wrapper.find('[data-testid="backlog-empty"]').exists()).toBe(false)
  })

  it('says the same for a project without items', async () => {
    const wrapper = await mountView([])
    await wrapper.findAll('.filter-select')[0].setValue('p1')
    await flushPromises()

    expect(wrapper.text()).toContain(en.llc.backlog.noMatch)
    expect(wrapper.find('[data-testid="backlog-empty"]').exists()).toBe(false)
  })
})
