// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #12695: a card is added from a column of the Kanban and sprint boards, and lands in that column.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()
const route = { params: { companyId: 'c1', boardId: 'b1' }, query: {} as Record<string, string>, hash: '' }

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('@/composables/useLiveEvents', () => ({ useLiveEvents: () => ({ subscribe: () => vi.fn() }) }))

import KanbanBoardView from '../KanbanBoardView.vue'
import SprintBoardView from '../SprintBoardView.vue'
import BacklogCreateModal from '@/components/llc/BacklogCreateModal.vue'
import HandoffModal from '@/components/llc/HandoffModal.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const column = (id: string, name: string, status: string) => ({ id, name, status_filter: [status], wip_limit: null })
const COLUMNS = [
  column('col-backlog', 'Backlog', 'backlog'),
  column('col-ready', 'Ready', 'ready'),
  column('col-review', 'In Review', 'in_review'),
]
const CREATED = {
  id: 'wi-9', identifier: 'WI-9', title: 'New one', type: 'pbi', status: 'backlog', priority: 'medium',
  story_points: null, assignee_agent_id: null, assignee_user_id: null, assignee_type: null,
  assignee_name: null, linked_pr_urls: [], column_id: 'col-backlog',
}
let projectId: string | null = 'p1'
let created = false
let reread: 'ok' | 'fails' | 'without the card' = 'ok'

enableAutoUnmount(afterEach)

beforeEach(() => {
  projectId = 'p1'
  created = false
  reread = 'ok'
  post.mockReset().mockImplementation(async (url: string) => {
    if (url === '/api/llc/work-items') created = true
    return { ...CREATED }
  })
  get.mockReset().mockImplementation(async (url: string) => {
    if (url.endsWith('/items')) {
      if (created && reread === 'fails') throw new Error('HTTP 503: unavailable')
      const cards = created && reread === 'ok' ? [{ ...CREATED }] : []
      return { columns: [{ id: 'col-backlog', items: cards }] }
    }
    if (url.endsWith('/burndown')) return { series: [] }
    if (url.includes('/sprints/')) return { id: 's1', project_id: 'p1', name: 'Sprint 1', status: 'active' }
    return { columns: COLUMNS, project_id: projectId, sprint_id: url.includes('/boards/') ? 's1' : null }
  })
})

describe.each([
  ['KanbanBoardView', KanbanBoardView, {}],
  ['SprintBoardView', SprintBoardView, { sprint_id: 's1' }],
])('%s: add a card in a column (#12695)', (_name, View, scope) => {
  async function mountView() {
    const wrapper = mount(View as typeof KanbanBoardView, {
      attachTo: document.body,
      global: { plugins: [i18n], stubs: { WorkItemDetail: true, HandoffModal: true } },
    })
    await flushPromises()
    return wrapper
  }

  async function submit(wrapper: Awaited<ReturnType<typeof mountView>>, columnId: string) {
    await wrapper.get(`[data-row-control="add:${columnId}"]`).trigger('click')
    const modal = wrapper.getComponent(BacklogCreateModal)
    const title = document.body.querySelector<HTMLInputElement>('[role="dialog"] input[type="text"]')!
    title.value = 'New one'
    title.dispatchEvent(new Event('input'))
    await flushPromises()
    const create = [...document.body.querySelectorAll('button')].find(b => b.textContent?.trim() === en.common.create)!
    create.click()
    await vi.waitFor(() => expect(modal.emitted('created')).toBeTruthy())
    await flushPromises()
  }
  const moves = () => post.mock.calls.filter(([url]) => url === '/api/llc/boards/b1/move')

  it('creates in the board scope, then moves the card to the column it was added from', async () => {
    const wrapper = await mountView()
    await submit(wrapper, 'col-ready')

    expect(post).toHaveBeenCalledWith('/api/llc/work-items', expect.objectContaining({
      company_id: 'c1', project_id: 'p1', title: 'New one', ...scope,
    }))
    await vi.waitFor(() => expect(moves()).toEqual([
      ['/api/llc/boards/b1/move', { work_item_id: 'wi-9', column_id: 'col-ready' }],
    ]))
  })

  it('moves nothing when the card is added in the backlog column', async () => {
    const wrapper = await mountView()
    await submit(wrapper, 'col-backlog')

    await vi.waitFor(() => expect(wrapper.find('[data-row-control="open:wi-9"]').exists()).toBe(true))
    expect(moves()).toEqual([])
  })

  const notice = (wrapper: Awaited<ReturnType<typeof mountView>>) => wrapper.find('[data-testid="add-card-notice"]')
  const said = en.llc.board.addedNotShown.replace('{title}', 'New one')

  it.each(['fails', 'without the card'] as const)('says the card was created when the reread %s', async outcome => {
    reread = outcome
    const wrapper = await mountView()
    await submit(wrapper, 'col-ready')

    await vi.waitFor(() => expect(notice(wrapper).text()).toContain(said))
    expect(moves()).toEqual([])
  })

  it('stops saying so once Retry shows the card', async () => {
    reread = 'fails'
    const wrapper = await mountView()
    await submit(wrapper, 'col-ready')
    await vi.waitFor(() => expect(notice(wrapper).exists()).toBe(true))

    reread = 'ok'
    await wrapper.findAll('button').find(b => b.text() === en.llc.board.retry)!.trigger('click')

    await vi.waitFor(() => expect(wrapper.find('[data-row-control="open:wi-9"]').exists()).toBe(true))
    expect(notice(wrapper).exists()).toBe(false)
  })

  it('shows a refused move, and the card stays in the backlog', async () => {
    const wrapper = await mountView()
    const accept = post.getMockImplementation()!
    post.mockImplementation(async (url: string) => {
      if (url.endsWith('/move')) throw Object.assign(new Error('HTTP 403: refused'), { status: 403 })
      return accept(url)
    })
    await submit(wrapper, 'col-ready')

    await vi.waitFor(() => expect(wrapper.text()).toContain(en.llc.board.moveRefusedForbidden))
    expect(wrapper.find('[data-row-control="open:wi-9"]').exists()).toBe(true)
    expect(notice(wrapper).exists()).toBe(false)
  })

  it('drops an earlier refusal when the next card is added in the backlog column', async () => {
    const wrapper = await mountView()
    const accept = post.getMockImplementation()!
    post.mockImplementation(async (url: string) => {
      if (url.endsWith('/move')) throw Object.assign(new Error('HTTP 403: refused'), { status: 403 })
      return accept(url)
    })
    await submit(wrapper, 'col-ready')
    await vi.waitFor(() => expect(wrapper.text()).toContain(en.llc.board.moveRefusedForbidden))

    await submit(wrapper, 'col-backlog')

    expect(wrapper.text()).not.toContain(en.llc.board.moveRefusedForbidden)
  })

  it('asks for the handoff before a card added in the review column is moved there', async () => {
    const wrapper = await mountView()
    await submit(wrapper, 'col-review')

    await vi.waitFor(() => expect(wrapper.findComponent(HandoffModal).exists()).toBe(true))
    expect(moves()).toEqual([])
  })

  it('returns focus to the column button when the form is cancelled', async () => {
    const wrapper = await mountView()
    const button = wrapper.get('[data-row-control="add:col-ready"]')
    await button.trigger('click')
    ;[...document.body.querySelectorAll('button')].find(b => b.textContent?.trim() === en.common.cancel)!.click()

    await vi.waitFor(() => expect(document.activeElement).toBe(button.element))
    expect(wrapper.findComponent(BacklogCreateModal).exists()).toBe(false)
  })

  it('shows the refusal when the server does not let this user create', async () => {
    post.mockReset().mockRejectedValue(new Error('HTTP 403: Not a member of this company'))
    const wrapper = await mountView()
    await wrapper.get('[data-row-control="add:col-ready"]').trigger('click')
    const title = document.body.querySelector<HTMLInputElement>('[role="dialog"] input[type="text"]')!
    title.value = 'New one'
    title.dispatchEvent(new Event('input'))
    await flushPromises()
    ;[...document.body.querySelectorAll('button')].find(b => b.textContent?.trim() === en.common.create)!.click()
    await flushPromises()

    expect(document.body.textContent).toContain('Not a member of this company')
    expect(moves()).toEqual([])
  })
})

describe('KanbanBoardView without a project (#12695)', () => {
  it('offers no add action, because a new card would belong to no board', async () => {
    projectId = null
    const wrapper = mount(KanbanBoardView, { global: { plugins: [i18n] } })
    await flushPromises()

    expect(wrapper.findAll('.column-title').map(n => n.text())).toEqual(['Backlog', 'Ready', 'In Review'])
    expect(wrapper.find('[data-row-control^="add:"]').exists()).toBe(false)
  })
})
