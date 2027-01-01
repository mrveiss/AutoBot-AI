// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #24517: a card on the Kanban and sprint boards is opened and moved without a pointer.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils'
import userEvent from '@testing-library/user-event'
import { createI18n } from 'vue-i18n'
import { LIVE_REGION_ID } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()
const liveHandlers: Array<(ev: { payload: Record<string, unknown> }) => void> = []
const replace = vi.fn()
const route = { params: { companyId: 'c1', boardId: 'b1' }, query: {} as Record<string, string>, hash: '' }

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push: vi.fn(), replace }),
}))
vi.mock('@/composables/useLiveEvents', () => ({
  useLiveEvents: () => ({
    subscribe: (_channel: string, handler: (ev: { payload: Record<string, unknown> }) => void) => {
      liveHandlers.push(handler)
      return vi.fn()
    },
  }),
}))

import KanbanBoardView from '../KanbanBoardView.vue'
import SprintBoardView from '../SprintBoardView.vue'
import WorkItemDetail from '../WorkItemDetail.vue'
import BoardCardMoveMenu from '@/components/llc/BoardCardMoveMenu.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const column = (id: string, name: string, status: string) => ({ id, name, status_filter: [status], wip_limit: null })
const COLUMNS = [
  column('col-ready', 'Ready', 'ready'),
  column('col-progress', 'In Progress', 'in_progress'),
  column('col-review', 'In Review', 'in_review'),
]
const CARD = {
  id: 'wi-1', identifier: 'WI-1', title: 'First', type: 'task', status: 'ready', priority: 'medium',
  story_points: null, assignee_agent_id: null, assignee_user_id: 'u1', assignee_type: 'user',
  assignee_name: 'Pat Person', linked_pr_urls: [], column_id: 'col-ready',
}

enableAutoUnmount(afterEach)

beforeEach(() => {
  route.query = {}
  replace.mockReset()
  post.mockReset().mockResolvedValue({})
  get.mockReset().mockImplementation(async (url: string) => {
    if (url.endsWith('/items')) return { columns: [{ id: 'col-ready', items: [{ ...CARD }] }] }
    if (url.includes('/work-items/')) return { ...CARD }
    return { columns: COLUMNS, sprint_id: null }
  })
  document.getElementById(LIVE_REGION_ID)?.remove()
})

describe.each([
  ['KanbanBoardView', KanbanBoardView, '.kanban-column', '.board-layout'],
  ['SprintBoardView', SprintBoardView, '.board-column', '.board-columns'],
])('%s without a pointer (#24517)', (_name, View, columnSelector, rootSelector) => {
  async function mountView() {
    const wrapper = mount(View as typeof KanbanBoardView, {
      attachTo: document.body, // focus only moves inside the document
      global: { plugins: [i18n], stubs: { WorkItemDetail: true, HandoffModal: true } },
    })
    await flushPromises()
    return wrapper
  }
  type Board = Awaited<ReturnType<typeof mountView>>

  const el = (wrapper: Board, key: string) => wrapper.get(`[data-row-control="${key}"]`).element as HTMLElement
  const itemReads = () => get.mock.calls.filter(([url]) => String(url).startsWith('/api/llc/work-items/'))
  const announced = () => document.getElementById(LIVE_REGION_ID)?.textContent ?? ''
  const menuItems = () => [...document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')]
  /** The index of the column that shows the card. */
  const columnOfCard = (wrapper: Board) =>
    wrapper.findAll(columnSelector).findIndex(c => c.find('[data-row-control="open:wi-1"]').exists())
  const live = (columnId: string | null) =>
    liveHandlers.at(-1)!({ payload: { work_item_id: 'wi-1', column_id: columnId } })

  async function pressEnter(element: HTMLElement) {
    element.focus()
    await userEvent.setup().keyboard('{Enter}')
    await flushPromises()
  }

  async function openMenu(wrapper: Board) {
    await pressEnter(el(wrapper, 'move:wi-1'))
    await vi.waitFor(() => expect(menuItems().length).toBeGreaterThan(0))
  }

  async function moveTo(wrapper: Board, name: string) {
    await openMenu(wrapper)
    await pressEnter(menuItems().find(i => i.textContent?.trim() === name)!)
  }

  it('opens an item with Enter on a link named after it, once', async () => {
    const wrapper = await mountView()
    const open = el(wrapper, 'open:wi-1')
    expect(open.tagName).toBe('A')
    expect(open.textContent?.trim()).toBe('First')
    expect(open.getAttribute('draggable')).toBe('false') // so a drag that starts on the title drags the card

    await pressEnter(open)

    expect(itemReads()).toEqual([['/api/llc/work-items/wi-1']])
    expect(wrapper.findComponent(WorkItemDetail).exists()).toBe(true)
  })

  it('leads the title to an address this board opens the item from', async () => {
    const wrapper = await mountView()
    expect(el(wrapper, 'open:wi-1').getAttribute('href')).toBe('?task=wi-1')
    route.query = { task: 'wi-1' } // what a ctrl or middle click on that link loads

    const linked = await mountView()

    expect(itemReads()).toEqual([['/api/llc/work-items/wi-1']])
    expect(replace).toHaveBeenCalledWith({ query: {}, hash: '' })
    expect(linked.findComponent(WorkItemDetail).exists()).toBe(true)
  })

  /** Holds every item read until the test answers it. */
  function holdItemReads() {
    const answers: Array<(item: unknown) => void> = []
    get.mockImplementation((url: string) => {
      if (url.includes('/work-items/')) return new Promise(resolve => answers.push(resolve))
      if (url.endsWith('/items')) return Promise.resolve({ columns: [{ id: 'col-ready', items: [{ ...CARD }] }] })
      return Promise.resolve({ columns: COLUMNS, sprint_id: null })
    })
    return answers
  }

  it('shows the item opened last, whichever answer comes last', async () => {
    const wrapper = await mountView()
    const answers = holdItemReads()
    await wrapper.get('.work-card').trigger('click')
    await wrapper.get('.work-card').trigger('click')

    answers[1]({ ...CARD, title: 'Newer' })
    await flushPromises()
    answers[0]({ ...CARD, title: 'Older' })
    await flushPromises()

    expect(wrapper.findComponent(WorkItemDetail).props('item')).toMatchObject({ title: 'Newer' })
  })

  it('opens nothing when the panel was closed while the item was loading', async () => {
    const wrapper = await mountView()
    const answers = holdItemReads()
    await wrapper.get('.work-card').trigger('click')

    await (wrapper.vm as unknown as { closeDetail: () => Promise<void> }).closeDetail()
    answers[0]({ ...CARD })
    await flushPromises()

    expect(wrapper.findComponent(WorkItemDetail).exists()).toBe(false)
    expect(wrapper.find('.detail-fetch-state').exists()).toBe(false)
  })

  it('still opens from a click elsewhere on the card, once, and returns focus to the title', async () => {
    const wrapper = await mountView()
    await wrapper.get('.work-card').trigger('click')
    await flushPromises()
    expect(itemReads()).toHaveLength(1)

    wrapper.findComponent(WorkItemDetail).vm.$emit('close')
    await flushPromises()

    expect(document.activeElement).toBe(el(wrapper, 'open:wi-1'))
  })

  it('returns focus to the title when the card changed column, and to the board when it is gone', async () => {
    const wrapper = await mountView()
    await pressEnter(el(wrapper, 'open:wi-1'))
    live('col-progress')
    await flushPromises()
    wrapper.findComponent(WorkItemDetail).vm.$emit('close')
    await flushPromises()
    expect(columnOfCard(wrapper)).toBe(1)
    expect(document.activeElement).toBe(el(wrapper, 'open:wi-1'))

    await pressEnter(el(wrapper, 'open:wi-1'))
    live(null)
    wrapper.findComponent(WorkItemDetail).vm.$emit('close')
    await flushPromises()
    expect(document.activeElement).toBe(wrapper.get(rootSelector).element)
  })

  it('offers the other columns, moves with the drop call, announces it and keeps focus on the card', async () => {
    const wrapper = await mountView()
    await openMenu(wrapper)
    expect(menuItems().map(i => i.textContent?.trim())).toEqual(['In Progress', 'In Review'])

    await pressEnter(menuItems()[0])

    await vi.waitFor(() => expect(announced()).toBe('First moved to In Progress.'))
    expect(post).toHaveBeenCalledWith('/api/llc/boards/b1/move', { work_item_id: 'wi-1', column_id: 'col-progress' })
    expect(columnOfCard(wrapper)).toBe(1)
    await vi.waitFor(() => expect(document.activeElement).toBe(el(wrapper, 'move:wi-1')))
    expect(itemReads()).toEqual([]) // neither the menu nor its items opened the card
  })

  it('rolls back and says why when the server refuses the move', async () => {
    post.mockRejectedValue(Object.assign(new Error('server wording'), { status: 409 }))
    const wrapper = await mountView()

    await moveTo(wrapper, 'In Progress')

    await vi.waitFor(() => expect(wrapper.find('.board-load-error[role="alert"]').exists()).toBe(true))
    expect(wrapper.get('.board-load-error-detail').text()).toBe(en.llc.board.moveRefusedStatus)
    expect(columnOfCard(wrapper)).toBe(0)
    await vi.waitFor(() => expect(document.activeElement).toBe(el(wrapper, 'move:wi-1')))
    expect(announced()).toBe('')
  })

  /** The stubbed handoff dialog, once the review column was chosen. */
  async function openReview(wrapper: Board) {
    await moveTo(wrapper, 'In Review')
    await vi.waitFor(() => expect(wrapper.findComponent({ name: 'HandoffModal' }).exists()).toBe(true))
    return wrapper.findComponent({ name: 'HandoffModal' })
  }

  it('asks for the reviewer, and sends no move, for the review column', async () => {
    const wrapper = await mountView()

    await openReview(wrapper)

    expect(post).not.toHaveBeenCalled()
    expect(columnOfCard(wrapper)).toBe(0)
    expect(document.activeElement).toBe(el(wrapper, 'move:wi-1')) // what the dialog will return focus to
  })

  it('announces a completed handoff and keeps focus on the card in review', async () => {
    const wrapper = await mountView()
    const dialog = await openReview(wrapper)
    get.mockImplementation(async (url: string) => {
      if (url.endsWith('/items')) return { columns: [{ id: 'col-review', items: [{ ...CARD, column_id: 'col-review' }] }] }
      return { columns: COLUMNS, sprint_id: null }
    })

    dialog.vm.$emit('done')

    await vi.waitFor(() => expect(announced()).toBe('First moved to In Review.'))
    expect(columnOfCard(wrapper)).toBe(2)
    await vi.waitFor(() => expect(document.activeElement).toBe(el(wrapper, 'move:wi-1')))
  })

  it('moves and announces nothing when the handoff is cancelled', async () => {
    const wrapper = await mountView()
    const dialog = await openReview(wrapper)

    dialog.vm.$emit('close')
    await flushPromises()

    expect(wrapper.findComponent({ name: 'HandoffModal' }).exists()).toBe(false)
    expect(columnOfCard(wrapper)).toBe(0)
    expect(document.activeElement).toBe(el(wrapper, 'move:wi-1'))
    expect(post).not.toHaveBeenCalled()
    expect(announced()).toBe('')
  })

  it('starts no second move while one is being saved', async () => {
    post.mockImplementation(() => new Promise(() => {}))
    const wrapper = await mountView()
    await moveTo(wrapper, 'In Progress')
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))

    await openMenu(wrapper)
    expect(el(wrapper, 'move:wi-1').getAttribute('aria-disabled')).toBe('true')
    expect(menuItems().every(i => i.getAttribute('aria-disabled') === 'true')).toBe(true)
    await pressEnter(menuItems()[0])
    wrapper.findComponent(BoardCardMoveMenu).vm.$emit('move', 'col-ready') // past the disabled items
    await wrapper.get('.work-card').trigger('dragstart')
    await wrapper.findAll(columnSelector)[0].trigger('drop')
    await new Promise(resolve => setTimeout(resolve, 0)) // the menu's move waits one task
    await flushPromises()

    expect(post).toHaveBeenCalledTimes(1)
    expect(columnOfCard(wrapper)).toBe(1)
  })

  it('keeps watching an open menu after a change that redraws nothing', async () => {
    const wrapper = await mountView()
    await openMenu(wrapper)
    const vm = wrapper.vm as unknown as { items: Array<{ assignee_type: string }> }
    vm.items[0].assignee_type = 'agent' // neither board is grouped here: the card stays as drawn
    await new Promise(resolve => setTimeout(resolve, 0))
    await flushPromises()
    expect(menuItems().length).toBeGreaterThan(0)

    live('col-progress')

    await vi.waitFor(() => expect(document.activeElement).toBe(el(wrapper, 'move:wi-1')))
  })

  it('keeps focus on the card when a live update moves it under the open menu', async () => {
    const wrapper = await mountView()
    await openMenu(wrapper)

    live('col-progress')

    await vi.waitFor(() => expect(document.activeElement).toBe(el(wrapper, 'move:wi-1')))
    expect(menuItems()).toEqual([])
    expect(post).not.toHaveBeenCalled()
  })

  it('leaves focus on the board when a live update removes the card under the open menu', async () => {
    const wrapper = await mountView()
    await openMenu(wrapper)

    live(null)

    await vi.waitFor(() => expect(document.activeElement).toBe(wrapper.get(rootSelector).element))
    expect(menuItems()).toEqual([])
  })
})
