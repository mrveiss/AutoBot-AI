// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #24530: every card of a grouped column is in exactly one lane, and both boards draw the same card.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils'
import userEvent from '@testing-library/user-event'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'c1', boardId: 'b1' }, query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('@/composables/useLiveEvents', () => ({ useLiveEvents: () => ({ subscribe: () => vi.fn() }) }))

import KanbanBoardView from '../KanbanBoardView.vue'
import SprintBoardView from '../SprintBoardView.vue'
import BoardWorkCard from '@/components/llc/BoardWorkCard.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const COLUMNS = [
  { id: 'col-ready', name: 'Ready', status_filter: ['ready'], wip_limit: null },
  { id: 'col-progress', name: 'In Progress', status_filter: ['in_progress'], wip_limit: null },
]
const card = (id: string, assignee: 'user' | 'agent' | null) => ({
  id, identifier: id.toUpperCase(), title: `Card ${id}`, type: 'task', status: 'ready', priority: 'medium',
  story_points: 2, assignee_agent_id: null, assignee_user_id: null, assignee_type: assignee,
  assignee_name: assignee ? 'Sam' : null, linked_pr_urls: [], column_id: 'col-ready',
})
const EVERY_KIND = [card('u', 'user'), card('a', 'agent'), card('n', null)]
let cards = EVERY_KIND

enableAutoUnmount(afterEach)

beforeEach(() => {
  cards = EVERY_KIND
  post.mockReset().mockResolvedValue({})
  get.mockReset().mockImplementation(async (url: string) => {
    if (url.endsWith('/items')) return { columns: [{ id: 'col-ready', items: cards.map(c => ({ ...c })) }] }
    return { columns: COLUMNS, sprint_id: null }
  })
})

async function mountBoard(View: typeof KanbanBoardView, attachTo?: Element) {
  const wrapper = mount(View, { attachTo, global: { plugins: [i18n], stubs: { WorkItemDetail: true } } })
  await flushPromises()
  return wrapper
}

async function mountGrouped(attachTo?: Element) {
  const wrapper = await mountBoard(KanbanBoardView, attachTo)
  await wrapper.get('.swimlane-toggle input').setValue(true)
  return wrapper
}
type Board = Awaited<ReturnType<typeof mountBoard>>

/** The identifiers each lane of the first column shows. */
const lanes = (wrapper: Board) =>
  Object.fromEntries(
    wrapper.findAll('.kanban-column')[0].findAll('[data-lane]').map(lane => [
      lane.attributes('data-lane'),
      lane.findAllComponents(BoardWorkCard).map(c => c.props('item').identifier),
    ]),
  )

describe('KanbanBoardView grouped by assignee type (#24530)', () => {
  it('shows every card in exactly one lane, unassigned ones included', async () => {
    const wrapper = await mountGrouped()

    expect(lanes(wrapper)).toEqual({ user: ['U'], agent: ['A'], unassigned: ['N'] })
    expect(wrapper.get('[data-lane="unassigned"]').text()).toContain(en.llc.executorRollup.class.unassigned)
  })

  it('shows the unassigned lane only when it has a card', async () => {
    cards = [card('u', 'user')]
    const wrapper = await mountGrouped()

    expect(lanes(wrapper)).toEqual({ user: ['U'], agent: [] })
  })

  it('drags and moves a card from the unassigned lane like any other', async () => {
    const wrapper = await mountGrouped()
    const unassigned = wrapper.get('[data-lane="unassigned"]').getComponent(BoardWorkCard)
    expect(unassigned.attributes('draggable')).toBe('true')

    await unassigned.trigger('dragstart')
    await wrapper.findAll('.kanban-column')[1].trigger('drop')
    await flushPromises()

    expect(post).toHaveBeenCalledWith('/api/llc/boards/b1/move', { work_item_id: 'n', column_id: 'col-progress' })
    expect(lanes(wrapper)).toEqual({ user: ['U'], agent: ['A'] })
  })

  it('moves a card from the unassigned lane through its menu', async () => {
    const wrapper = await mountGrouped(document.body) // the menu takes focus only inside the document
    const user = userEvent.setup()
    wrapper.get<HTMLElement>('[data-lane="unassigned"] [data-row-control="move:n"]').element.focus()
    await user.keyboard('{Enter}')
    const items = () => [...document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')]
    await vi.waitFor(() => expect(items()).toHaveLength(1))

    items()[0].focus()
    await user.keyboard('{Enter}')

    await vi.waitFor(() => expect(post).toHaveBeenCalledWith(
      '/api/llc/boards/b1/move', { work_item_id: 'n', column_id: 'col-progress' },
    ))
    const second = wrapper.findAll('.kanban-column')[1]
    expect(second.get('[data-lane="unassigned"]').text()).toContain('Card n')
  })
})

describe('the card both boards draw (#24530)', () => {
  it.each([
    ['KanbanBoardView', KanbanBoardView],
    ['SprintBoardView', SprintBoardView as typeof KanbanBoardView],
  ])('%s shows it without the page-panel class names that restyle it', async (_name, View) => {
    const wrapper = await mountBoard(View)
    const shown = wrapper.findAllComponents(BoardWorkCard)

    expect(shown).toHaveLength(3)
    expect(shown[0].text()).toContain('Card u')
    expect(shown[0].find('.card-title, .card-header, .card-footer').exists()).toBe(false)
  })
})
