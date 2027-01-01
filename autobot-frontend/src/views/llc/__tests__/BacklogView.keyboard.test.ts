// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #24511: a backlog item is opened and moved without a pointer. jsdom does not turn Enter into a click, so
// "the keyboard opens it" is: the control is a native button, it takes focus, and its click opens.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { nextTick } from 'vue'
import { LIVE_REGION_ID } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'c1' }, query: {}, hash: '' }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

import BacklogView from '../BacklogView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const row = (id: string, title: string) =>
  ({ id, identifier: `K-${id}`, title, type: 'task', status: 'ready', priority: 'low', story_points: null })
const ROWS = [row('a', 'Alpha'), row('b', 'Hidden'), row('c', 'Alpine')]

enableAutoUnmount(afterEach)

async function mountView() {
  const wrapper = mount(BacklogView, {
    attachTo: document.body, // focus only moves inside the document
    global: { plugins: [i18n], stubs: { LlcBreadcrumb: true, 'router-link': true, BacklogHierarchyPanel: true, WorkItemDetail: true } },
  })
  await flushPromises()
  return wrapper
}
type View = Awaited<ReturnType<typeof mountView>>

const control = (wrapper: View, key: string) => wrapper.get(`[data-row-control="${key}"]`)
const el = (wrapper: View, key: string) => control(wrapper, key).element as HTMLButtonElement
const titles = (wrapper: View) => wrapper.findAll('[data-row-control^="open:"]').map(b => b.text())
const detail = (wrapper: View) => wrapper.findComponent({ name: 'WorkItemDetail' })
const itemReads = () => get.mock.calls.filter(([url]) => String(url).startsWith('/api/llc/work-items/'))
const announced = () => document.getElementById(LIVE_REGION_ID)?.textContent ?? ''

async function press(wrapper: View, key: string) {
  el(wrapper, key).focus()
  await control(wrapper, key).trigger('click')
  await flushPromises()
}

beforeEach(() => {
  post.mockReset().mockResolvedValue({ updated: 3 })
  get.mockReset().mockImplementation(async (url: string) => {
    const id = url.match(/work-items\/([^/?]+)$/)?.[1]
    if (id) return { id, title: id }
    return url.includes('/projects') ? [] : { items: ROWS.map(r => ({ ...r })) }
  })
  document.getElementById(LIVE_REGION_ID)?.remove()
})

describe('BacklogView opening a row (#24511)', () => {
  it('opens an item from a button named after it, once', async () => {
    const wrapper = await mountView()
    const open = el(wrapper, 'open:a')

    expect(open.tagName).toBe('BUTTON')
    expect(open.textContent?.trim()).toBe('Alpha')
    await press(wrapper, 'open:a')

    expect(itemReads()).toEqual([['/api/llc/work-items/a']])
    expect(detail(wrapper).props('item')).toEqual({ id: 'a', title: 'a' })
  })

  it('returns focus to that button when the panel closes, also after the list was re-read', async () => {
    const wrapper = await mountView()
    await press(wrapper, 'open:c')
    el(wrapper, 'open:c').blur()
    const vm = wrapper.vm as unknown as { refreshList: () => Promise<void> }
    await vm.refreshList()

    detail(wrapper).vm.$emit('close')
    await flushPromises()

    expect(detail(wrapper).exists()).toBe(false)
    expect(document.activeElement).toBe(el(wrapper, 'open:c'))
  })

  it('returns focus to the row button after a pointer click on the row', async () => {
    const wrapper = await mountView()
    await wrapper.get('.backlog-row').trigger('click')
    await flushPromises()

    detail(wrapper).vm.$emit('close')
    await flushPromises()

    expect(document.activeElement).toBe(el(wrapper, 'open:a'))
  })

  it('leaves the checkbox selecting without opening', async () => {
    const wrapper = await mountView()
    await wrapper.get('.backlog-row input[type="checkbox"]').trigger('click')
    await flushPromises()

    expect(itemReads()).toEqual([])
  })
})

describe('BacklogView moving a row without a pointer (#24511)', () => {
  const REORDER = '/api/llc/companies/c1/backlog/reorder'

  it('sends the order a drag would, announces it and keeps focus on the moved item', async () => {
    const wrapper = await mountView()
    await press(wrapper, 'down:a')

    expect(post).toHaveBeenCalledWith(REORDER, { work_item_ids: ['b', 'a', 'c'] })
    expect(titles(wrapper)).toEqual(['Hidden', 'Alpha', 'Alpine'])
    expect(document.activeElement).toBe(el(wrapper, 'down:a'))
    await vi.waitFor(() => expect(announced()).toBe('Alpha moved to position 2 of 3.'))
  })

  it('does nothing above the first row or below the last, and says the button is off', async () => {
    const wrapper = await mountView()
    await press(wrapper, 'up:a')
    await press(wrapper, 'down:c')

    expect(post).not.toHaveBeenCalled()
    expect(control(wrapper, 'up:a').attributes('aria-disabled')).toBe('true')
    expect(control(wrapper, 'down:c').attributes('aria-disabled')).toBe('true')
    expect(control(wrapper, 'down:a').attributes('aria-disabled')).toBeUndefined()
    expect(control(wrapper, 'up:a').attributes('aria-label')).toBe('Move Alpha up')
  })

  it('moves past the previous row shown when the list is filtered', async () => {
    const wrapper = await mountView()
    await wrapper.get('.filter-search').setValue('alp')
    await press(wrapper, 'up:c')

    expect(post).toHaveBeenCalledWith(REORDER, { work_item_ids: ['c', 'a', 'b'] })
    expect(titles(wrapper)).toEqual(['Alpine', 'Alpha'])
    await vi.waitFor(() => expect(announced()).toBe('Alpine moved to position 1 of 2.'))
  })

  it('rolls back, says so and announces no move when the server refuses', async () => {
    const wrapper = await mountView()
    post.mockRejectedValueOnce(new Error('HTTP 500'))
    await press(wrapper, 'down:a')
    await nextTick()

    expect(titles(wrapper)).toEqual(['Alpha', 'Hidden', 'Alpine'])
    expect(wrapper.get('[data-testid="reorder-failed"]').text()).toContain(en.llc.board.moveFailed)
    expect(document.activeElement).toBe(el(wrapper, 'down:a'))
    expect(announced()).toBe('')
  })

  it('starts no second move while one is being saved', async () => {
    const wrapper = await mountView()
    let accept: (value: unknown) => void = () => {}
    post.mockImplementationOnce(() => new Promise((resolve) => { accept = resolve }))
    await press(wrapper, 'down:a')
    await press(wrapper, 'down:a')

    expect(post).toHaveBeenCalledTimes(1)
    accept({ updated: 3 })
    await flushPromises()
    await press(wrapper, 'down:a')
    expect(post).toHaveBeenCalledTimes(2)
  })

  it('opens nothing when a move button is clicked', async () => {
    const wrapper = await mountView()
    await press(wrapper, 'down:a')

    expect(itemReads()).toEqual([])
  })
})
