// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #14007: `?task=<id>` opens that work item on the backlog, once.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const replace = vi.fn()
const route = await vi.hoisted(async () => {
  const { reactive } = await import('vue')
  return reactive({ params: { companyId: 'c1' }, query: {} as Record<string, string>, hash: '' })
})

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ push: vi.fn(), replace }) }))

import BacklogView from '../BacklogView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountView() {
  const wrapper = mount(BacklogView, {
    global: { plugins: [i18n], stubs: { LlcBreadcrumb: true, 'router-link': true, BacklogHierarchyPanel: true, WorkItemDetail: true } },
  })
  await flushPromises()
  return wrapper
}

const opened = (wrapper: Awaited<ReturnType<typeof mountView>>) => {
  const detail = wrapper.findComponent({ name: 'WorkItemDetail' })
  return detail.exists() ? (detail.props('item') as { id: string }).id : null
}

beforeEach(() => {
  route.query = {}
  replace.mockReset().mockImplementation(async (to: { query: Record<string, string> }) => { route.query = to.query })
  get.mockReset().mockImplementation(async (url?: string) => {
    if (url === '/api/llc/work-items/missing') throw new Error('HTTP 404')
    const id = url?.match(/work-items\/([^/?]+)$/)?.[1]
    if (id) return { id, title: id }
    return url?.includes('/projects') ? [] : { items: [] }
  })
})

describe('BacklogView task link (#14007)', () => {
  it('opens the linked work item and takes the link out of the address', async () => {
    route.query = { task: 'wi-1' }
    const wrapper = await mountView()

    expect(opened(wrapper)).toBe('wi-1')
    expect(route.query).toEqual({})
  })

  it('opens a second link while the view is open', async () => {
    route.query = { task: 'wi-1' }
    const wrapper = await mountView()
    route.query = { task: 'wi-2' }
    await flushPromises()

    expect(opened(wrapper)).toBe('wi-2')
  })

  it('says so for an item that does not exist or may not be seen', async () => {
    route.query = { task: 'missing' }
    const wrapper = await mountView()

    expect(wrapper.get('[data-testid="linked-item-failed"]').text()).toContain(en.llc.board.itemLoadFailed)
    expect(opened(wrapper)).toBeNull()
  })

  it('opens nothing without a link', async () => {
    const wrapper = await mountView()

    expect(opened(wrapper)).toBeNull()
    expect(replace).not.toHaveBeenCalled()
  })
})
