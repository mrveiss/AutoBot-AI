// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// GH#13993: the board-items endpoint (GET /api/llc/boards/{id}/items) nests
// work items inside each column — there is no top-level `items` key. The
// view previously read `itemsData.items`, which is always undefined, so the
// board rendered zero cards in every column regardless of backend data.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()

vi.mock('@/plugins/api', () => ({
  useApiClient: () => ({ get, post }),
}))

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'c1', boardId: 'b1' } }),
  useRouter: () => ({ push: vi.fn() }),
}))

const liveHandlers: Array<(ev: { payload: Record<string, unknown> }) => void> = []
vi.mock('@/composables/useLiveEvents', () => ({
  useLiveEvents: () => ({
    subscribe: vi.fn((_channel: string, handler: (ev: { payload: Record<string, unknown> }) => void) => {
      liveHandlers.push(handler)
      return vi.fn()
    }),
  }),
}))

import KanbanBoardView from '../KanbanBoardView.vue'
import contractCard from '../boardCardContract.json'
import { CARD_REREAD_DELAY_MS } from '@/composables/llc/useBoardLiveCards'

interface WorkItemLike {
  id: string
  column_id?: string
  assignee_type?: string | null
}

interface KanbanVm {
  columns: { id: string; title: string; wip_limit: number | null }[]
  items: WorkItemLike[]
}

// Shape actually returned by GET /api/llc/boards/{id}/items — items nested
// per-column, each carrying `column_id` + `assignee_type` (backend/llc/api/boards.py).
const BOARD_ITEMS_RESPONSE = {
  board: { id: 'b1', name: 'Board' },
  columns: [
    {
      id: 'col-ready',
      name: 'Ready',
      position: 0,
      status_filter: ['ready'],
      wip_limit: null,
      items: [
        {
          id: 'wi-1',
          identifier: 'WI-1',
          title: 'First',
          type: 'task',
          status: 'ready',
          priority: 'medium',
          story_points: null,
          assignee_agent_id: null,
          assignee_user_id: 'u1',
          assignee_type: 'user',
          assignee_name: 'Pat Person',
          linked_pr_urls: [],
          column_id: 'col-ready',
        },
      ],
      item_count: 1,
    },
    {
      id: 'col-progress',
      name: 'In Progress',
      position: 1,
      status_filter: ['in_progress'],
      wip_limit: null,
      items: [
        {
          id: 'wi-2',
          identifier: 'WI-2',
          title: 'Second',
          type: 'task',
          status: 'in_progress',
          priority: 'high',
          story_points: 3,
          assignee_agent_id: 'a1',
          assignee_user_id: null,
          assignee_type: 'agent',
          assignee_name: 'Ada Agent',
          linked_pr_urls: [],
          column_id: 'col-progress',
        },
      ],
      item_count: 1,
    },
  ],
}

// Shape actually returned by GET /api/llc/boards/{id} — see `_board_response`
// in autobot-backend/llc/api/boards.py. Columns carry `name` and
// `status_filter`; there is no `title` key. An earlier revision of this fixture
// claimed `title`, which is exactly the defect this file exists to catch.
const BOARD_RESPONSE = {
  id: 'b1',
  company_id: 'c1',
  project_id: null,
  sprint_id: null,
  type: 'kanban',
  name: 'Board',
  created_at: null,
  updated_at: null,
  columns: [
    { id: 'col-ready', name: 'Ready', position: 0, status_filter: ['ready'], wip_limit: null },
    { id: 'col-progress', name: 'In Progress', position: 1, status_filter: ['in_progress'], wip_limit: null },
  ],
}

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountView() {
  get.mockImplementation((url: string) => {
    if (url.endsWith('/items')) return Promise.resolve(structuredClone(BOARD_ITEMS_RESPONSE)) // a copy: a test that moves a card must not edit the next test's fixture
    return Promise.resolve(BOARD_RESPONSE)
  })
  const wrapper = mount(KanbanBoardView, {
    global: { plugins: [i18n], stubs: { WorkItemDetail: true } },
  })
  await flushPromises()
  return wrapper
}

describe('KanbanBoardView items wiring (GH#13993)', () => {
  beforeEach(() => {
    get.mockReset()
    post.mockReset()
  })

  it('flattens columns[].items from the board-items response into items', async () => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as KanbanVm

    expect(vm.items.map(i => i.id).sort()).toEqual(['wi-1', 'wi-2'])
  })

  it('renders a card per item — the board is not empty when the backend has items', async () => {
    const wrapper = await mountView()

    expect(wrapper.findAll('.work-card')).toHaveLength(2)
    expect(wrapper.text()).toContain('First')
    expect(wrapper.text()).toContain('Second')
  })

  // #15431: the card is the one `test_board_assignee_names_15431.py` proves the board endpoint builds.
  it('shows the assignee avatar and the PR mark for the card the endpoint sends', async () => {
    const column = { ...BOARD_ITEMS_RESPONSE.columns[0], items: [contractCard] }
    get.mockImplementation((url: string) =>
      Promise.resolve(url.endsWith('/items') ? { columns: [column] } : BOARD_RESPONSE),
    )
    const wrapper = mount(KanbanBoardView, { global: { plugins: [i18n], stubs: { WorkItemDetail: true } } })
    await flushPromises()

    expect(wrapper.find('.work-card .card-avatar').exists()).toBe(true)
    expect(wrapper.find('.work-card .pr-badge').exists()).toBe(true)
  })

  it('shows neither for a card with nobody assigned and no PR', async () => {
    const bare = { ...contractCard, assignee_name: null, linked_pr_urls: [] }
    const column = { ...BOARD_ITEMS_RESPONSE.columns[0], items: [bare] }
    get.mockImplementation((url: string) =>
      Promise.resolve(url.endsWith('/items') ? { columns: [column] } : BOARD_RESPONSE),
    )
    const wrapper = mount(KanbanBoardView, { global: { plugins: [i18n], stubs: { WorkItemDetail: true } } })
    await flushPromises()

    expect(wrapper.findAll('.work-card')).toHaveLength(1)
    expect(wrapper.find('.card-avatar').exists()).toBe(false)
    expect(wrapper.find('.pr-badge').exists()).toBe(false)
  })

  it('renders each column header from the `name` the board API actually sends', async () => {
    const wrapper = await mountView()

    // GH#13993: the view previously read `col.title`, a key `_board_response`
    // never emits, so every column header rendered blank.
    const headers = wrapper.findAll('.column-title').map(n => n.text())
    expect(headers).toEqual(['Ready', 'In Progress'])
  })

  it('assigns each item to its column via column_id from the response', async () => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as KanbanVm

    const wi1 = vm.items.find(i => i.id === 'wi-1')
    const wi2 = vm.items.find(i => i.id === 'wi-2')
    expect(wi1?.column_id).toBe('col-ready')
    expect(wi2?.column_id).toBe('col-progress')
  })

  it('swimlane split uses the backend vocabulary ("user"), not "human"', async () => {
    const wrapper = await mountView()
    // Enable swimlane grouping.
    await wrapper.find('.swimlane-toggle input').setValue(true)
    await flushPromises()

    // wi-1 (assignee_type "user") must land in the human swimlane and
    // wi-2 (assignee_type "agent") in the agent swimlane. Each column has
    // exactly one of the two types, so each column shows exactly one
    // populated lane and one empty lane — never both empty, which is what
    // happened while the filter compared against the literal "human".
    expect(wrapper.findAll('.work-card')).toHaveLength(2)
    expect(wrapper.findAll('.lane-empty')).toHaveLength(2)
  })

  it('locks a card while its move is pending, so a rollback cannot restore a stale column (#20930)', async () => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as {
      items: WorkItemLike[]
      onDragStart(item: WorkItemLike): void
      onDrop(col: string): Promise<void>
    }
    let settle: (err?: Error) => void = () => {}
    post.mockImplementation(() => new Promise((_, reject) => { settle = reject }))
    const card = vm.items.find(i => i.id === 'wi-1') as WorkItemLike
    vm.onDragStart(card)
    const first = vm.onDrop('col-progress')
    await flushPromises()
    expect(wrapper.find('.work-card[aria-busy="true"]').exists()).toBe(true)
    expect(wrapper.find("[role='status']").text()).toBe(en.llc.kanban.moving)

    vm.onDragStart(card) // refused: the first move has not settled
    await vm.onDrop('col-ready')
    expect(post).toHaveBeenCalledTimes(1)

    settle(new Error('refused'))
    await first
    await flushPromises()
    expect(card.column_id).toBe('col-ready')
    expect(wrapper.find('.work-card[aria-busy="true"]').exists()).toBe(false)
  })

  it('does not roll back over a column a live update placed while the move was pending (#20930)', async () => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as {
      items: WorkItemLike[]
      onDragStart(item: WorkItemLike): void
      onDrop(col: string): Promise<void>
    }
    let settle: (err?: Error) => void = () => {}
    post.mockImplementation(() => new Promise((_, reject) => { settle = reject }))
    const card = vm.items.find(i => i.id === 'wi-1') as WorkItemLike
    vm.onDragStart(card)
    const move = vm.onDrop('col-progress')
    card.column_id = 'col-done' // a /ws/live board event
    settle(new Error('refused'))
    await move
    expect(card.column_id).toBe('col-done')
  })

  it('rolls back the CURRENT card when onItemUpdated replaced the object that was dragged (#21032)', async () => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as {
      items: WorkItemLike[]
      onDragStart(item: WorkItemLike): void
      onDrop(col: string): Promise<void>
      onItemUpdated(updated: { id: string; title: string; type: string; status: string; priority: string }): void
    }
    let settle: (err?: Error) => void = () => {}
    post.mockImplementation(() => new Promise((_, reject) => { settle = reject }))
    const dragged = vm.items.find(i => i.id === 'wi-1') as WorkItemLike
    vm.onDragStart(dragged)
    const move = vm.onDrop('col-progress')
    // The detail panel saved the card while the move was pending: the list now holds a NEW object for it.
    vm.onItemUpdated({ id: 'wi-1', title: 'Renamed', type: 'task', status: 'ready', priority: 'medium' })
    const replacement = vm.items.find(i => i.id === 'wi-1') as WorkItemLike
    expect(replacement).not.toBe(dragged)
    expect(replacement.column_id).toBe('col-progress')

    settle(new Error('refused'))
    await move
    await flushPromises()

    expect(vm.items.find(i => i.id === 'wi-1')?.column_id).toBe('col-ready')
  })

  it('keeps the card where a live update placed it in the attempted column, and in a third column after replacement (#21792)', async () => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as {
      items: WorkItemLike[]
      onDragStart(item: WorkItemLike): void
      onDrop(col: string): Promise<void>
      onItemUpdated(updated: { id: string; title: string; type: string; status: string; priority: string }): void
    }
    const live = liveHandlers.at(-1) as (ev: { payload: Record<string, unknown> }) => void
    const rejects: Array<(err?: Error) => void> = []
    post.mockImplementation(() => new Promise((_, reject) => { rejects.push(reject) }))

    // Another actor committed the SAME column this move attempted: the card equals colId but is the server's.
    vm.onDragStart(vm.items.find(i => i.id === 'wi-1') as WorkItemLike)
    const same = vm.onDrop('col-progress')
    live({ payload: { work_item_id: 'wi-1', column_id: 'col-progress' } })
    rejects[0](new Error('refused'))
    await same
    expect(vm.items.find(i => i.id === 'wi-1')?.column_id).toBe('col-progress')

    // A third column after the card object was replaced.
    vm.onDragStart(vm.items.find(i => i.id === 'wi-1') as WorkItemLike)
    const third = vm.onDrop('col-done')
    vm.onItemUpdated({ id: 'wi-1', title: 'Renamed', type: 'task', status: 'ready', priority: 'medium' })
    live({ payload: { work_item_id: 'wi-1', column_id: 'col-review' } })
    rejects[1](new Error('refused'))
    await third
    await flushPromises()
    expect(vm.items.find(i => i.id === 'wi-1')?.column_id).toBe('col-review')
  })

  const wipDetail = { detail: { code: 'WIP_LIMIT_EXCEEDED', column: 'Done', wip_limit: 1, current_count: 1 } }
  const validationDetail = { detail: [{ loc: ['body', 'column_id'], msg: 'bad', type: 'value_error' }] }
  it.each([
    [409, null, en.llc.board.moveRefusedStatus],
    [422, wipDetail, en.llc.board.moveRefusedWipFull],
    [422, validationDetail, en.llc.board.moveFailed],
    [403, null, en.llc.board.moveRefusedForbidden],
    [500, null, en.llc.board.moveFailed],
  ])('shows the localised reason when the server refuses a move with %i (#20508)', async (status, details, reason) => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as {
      items: WorkItemLike[]
      onDragStart(item: WorkItemLike): void
      onDrop(col: string): Promise<void>
    }
    post.mockRejectedValue(Object.assign(new Error('server wording that must not be shown'), { status, details }))
    vm.onDragStart(vm.items.find(i => i.id === 'wi-1') as WorkItemLike)
    await vm.onDrop('col-progress')
    await flushPromises()

    const alert = wrapper.find('.board-load-error[role="alert"]')
    expect(alert.find('.board-load-error-text').text()).toBe(en.llc.board.moveFailed)
    expect(alert.find('.board-load-error-detail').text()).toBe(reason)
    expect(alert.text()).not.toContain('server wording')
  })
})

describe('KanbanBoardView drop into In Review (#21645)', () => {
  beforeEach(() => {
    get.mockReset()
    post.mockReset()
  })

  it('opens the reviewer dialog and sends no move', async () => {
    const wrapper = await mountView()
    const vm = wrapper.vm as unknown as {
      columns: Array<Record<string, unknown>>
      items: WorkItemLike[]
      onDragStart(item: WorkItemLike): void
      onDrop(col: string): Promise<void>
    }
    vm.columns.push({ id: 'col-review', name: 'In Review', status_filter: ['in_review'], wip_limit: null })
    const card = vm.items.find(i => i.id === 'wi-2') as WorkItemLike
    vm.onDragStart(card)
    await vm.onDrop('col-review')
    await flushPromises()

    expect(post).not.toHaveBeenCalled()
    expect(card.column_id).toBe('col-progress')
    const dialog = wrapper.findComponent({ name: 'HandoffModal' })
    expect(dialog.props()).toMatchObject({ workItemId: 'wi-2', direction: 'to_human' })
  })
})

describe('KanbanBoardView live reassignment (#24503)', () => {
  it('shows the new assignee and moves the card to their swimlane', async () => {
    get.mockReset()
    const wrapper = await mountView()
    await wrapper.find('.swimlane-toggle input').setValue(true)
    const saved = { id: 'wi-1', type: 'task', title: 'First', status: 'ready', priority: 'medium',
      assignee_type: 'agent', assignee_agent_id: 'a2', assignee_name: 'Grace Agent', linked_pr_urls: [] }
    get.mockResolvedValue(saved)
    vi.useFakeTimers()
    liveHandlers.at(-1)!({ payload: { work_item_id: 'wi-1', column_id: 'col-ready' } })
    await vi.advanceTimersByTimeAsync(CARD_REREAD_DELAY_MS)
    vi.useRealTimers()
    await flushPromises()

    const vm = wrapper.vm as unknown as { agentItems(col: string): Array<{ assignee_name: string }> }
    expect(vm.agentItems('col-ready').map(i => i.assignee_name)).toEqual(['Grace Agent'])
  })
})
