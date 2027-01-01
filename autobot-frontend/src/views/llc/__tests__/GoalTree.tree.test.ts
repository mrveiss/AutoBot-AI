// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #23405: the goal tree on the kit BaseTree. #24456: it shows what the server sends.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import type { components } from '@/types/generated/api'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))
vi.mock('@/composables/llc/useLlcCompanyContext', () => ({
  useLlcCompanyContext: () => ({ resolveCompanyId: () => Promise.resolve('coA') }),
}))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import GoalTree from '../GoalTree.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
type Schemas = components['schemas']
// The server's GoalResponse and WorkItemSummaryResponse, whole.
const goal = (id: string, parent: string | null, over: Partial<Schemas['GoalResponse']> = {}): Schemas['GoalResponse'] => ({
  id, company_id: 'coA', parent_goal_id: parent, title: `Goal ${id}`, description: null, level: 'mission',
  status: 'active', owner_agent_id: null, due_date: null, created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z', ...over,
})
const goals = [
  goal('a', null, { level: 'vision', owner_agent_id: 'node-1' }),
  goal('b', 'a', { status: 'on_hold' }),
  goal('c', 'b', { level: 'key_result' }),
  goal('d', null, { status: 'achieved', owner_agent_id: 'ops-slug' }),
  goal('e', null, { level: 'objective', status: 'draft', owner_agent_id: 'gone-7f3a' }),
  goal('f', null, { status: 'cancelled' }),
]
const item: Schemas['WorkItemSummaryResponse'] = {
  id: 'w1', identifier: 'OPS-7', title: 'Rotate keys', type: 'task', status: 'in_progress', priority: 'high',
  goal_id: 'd', parent_id: null, assignee_agent_id: null, assignee_user_id: null,
}
const orgChart = {
  nodes: [
    { id: 'lead', node_id: 'node-1', name: 'Ada', is_human: false, children: [
      { id: 'ops-slug', node_id: 'node-2', name: 'Grace', is_human: false },
    ] },
  ],
}

let tasks: () => Promise<unknown>
let list: () => Promise<unknown>
function serve(url: string): Promise<unknown> {
  if (url.endsWith('/org-chart')) return Promise.resolve(orgChart)
  if (url.endsWith('/members')) return Promise.resolve({ members: [], viewer_can_manage: false })
  if (url.endsWith('/tasks')) return tasks()
  return list()
}
const taskCalls = () => get.mock.calls.filter(([url]) => String(url).endsWith('/tasks'))

let wrapper: VueWrapper
async function show(): Promise<void> {
  wrapper = mount(GoalTree, { attachTo: document.body, global: { plugins: [i18n] } })
  await flushPromises()
}

const row = (key: string) => wrapper.find(`[data-tree-key="${key}"]`)
const clickRow = (key: string) => wrapper.find(`[data-tree-key="${key}"] > div .flex-1.text-sm`).trigger('click')
const chevron = (key: string) => wrapper.find(`[data-tree-key="${key}"] > div .aui-tree__chevron`)
const panel = () => wrapper.find('h2')

async function press(key: string, from: string): Promise<void> {
  ;(row(from).element as HTMLElement).focus()
  await row(from).trigger('keydown', { key })
  await flushPromises()
}

beforeEach(() => {
  list = () => Promise.resolve(goals)
  tasks = () => Promise.resolve([])
  get.mockImplementation(serve)
})

describe('GoalTree', () => {
  it('is a named tree with the roots open and deeper levels closed', async () => {
    await show()
    expect(wrapper.get('[role="tree"]').attributes('aria-label')).toBe(en.llc.goals.title)
    expect(row('a').attributes('aria-expanded')).toBe('true')
    expect(row('b').attributes('aria-expanded')).toBe('false')
    expect(row('c').exists()).toBe(false)
  })

  it('opens from the chevron without selecting', async () => {
    await show()
    await chevron('b').trigger('click')
    expect(row('c').exists()).toBe(true)
    expect(panel().exists()).toBe(false)
  })

  it('shows the linked items panel for the chosen goal and clears it when chosen again', async () => {
    await show()
    await clickRow('d')
    expect(panel().text()).toContain('Goal d')
    expect(row('d').attributes('aria-selected')).toBe('true')
    await clickRow('d')
    expect(panel().exists()).toBe(false)
    expect(row('d').attributes('aria-selected')).toBe('false')
  })

  it('opens and selects from the keyboard', async () => {
    await show()
    await press('ArrowRight', 'b')
    expect(row('c').exists()).toBe(true)
    await press('Enter', 'c')
    expect(panel().text()).toContain('Goal c')
  })

  it('says it is loading, then that there are no goals', async () => {
    list = () => new Promise(() => {})
    await show()
    expect(wrapper.text()).toContain(en.llc.goals.loading)
    wrapper.unmount()
    list = () => Promise.resolve([])
    await show()
    expect(wrapper.find('[data-testid="goals-empty"]').exists()).toBe(true)
    expect(wrapper.find('[role="tree"]').exists()).toBe(false)
  })

  it('shows the error and loads on retry', async () => {
    list = () => Promise.reject(new Error('goals are down'))
    await show()
    expect(wrapper.text()).toContain('goals are down')
    list = () => Promise.resolve(goals)
    await wrapper.findAll('button').find((b) => b.text() === en.llc.goals.retry)!.trigger('click')
    await flushPromises()
    expect(row('a').exists()).toBe(true)
  })
})

describe('GoalTree with the server shape', () => {
  const part = (key: string, id: string) => wrapper.find(`[data-tree-key="${key}"] > div [data-testid="${id}"]`)

  it('shows each level and status in words, each status with its colour', async () => {
    await show()
    await press('ArrowRight', 'b')
    const { goalStatus, goalLevel } = en.llc.enums
    expect(part('a', 'goal-level').text()).toBe(goalLevel.vision)
    expect(part('c', 'goal-level').text()).toBe(goalLevel.key_result)
    const statuses = ['a', 'b', 'd', 'e', 'f'].map((key) => part(key, 'goal-status'))
    expect(statuses.map((s) => s.text())).toEqual(
      [goalStatus.active, goalStatus.on_hold, goalStatus.achieved, goalStatus.draft, goalStatus.cancelled],
    )
    expect(new Set(statuses.map((s) => s.classes().join(' '))).size).toBe(5)
  })

  it('still shows a level and status this build does not know, readably', async () => {
    list = () => Promise.resolve([goal('z', null, { level: 'north_star', status: 'needs_review' })])
    await show()
    expect(part('z', 'goal-level').text()).toBe('north star')
    expect(part('z', 'goal-status').text()).toBe('needs review')
  })

  it('names the owner by node id or slug, and never shows an id it cannot name', async () => {
    await show()
    expect(part('a', 'goal-owner').text()).toBe('Ada')
    expect(part('d', 'goal-owner').text()).toBe('Grace')
    expect(part('e', 'goal-owner').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('gone-7f3a')
  })

  it('fetches the linked items every time a goal is chosen, and counts them', async () => {
    tasks = () => Promise.resolve([item])
    await show()
    await clickRow('d')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/api/llc/goals/d/tasks')
    expect(wrapper.find('ul:not([role])').text()).toContain('OPS-7')
    expect(part('d', 'goal-item-count').text()).toBe('1 items')
    await clickRow('d')
    await clickRow('d')
    await flushPromises()
    expect(taskCalls()).toHaveLength(2)
  })

  it('tells loading, none and failed apart', async () => {
    let fail: (reason: Error) => void = () => {}
    tasks = () => new Promise((_resolve, reject) => { fail = reject })
    await show()
    await clickRow('d')
    expect(wrapper.text()).toContain(en.llc.goals.loadingItems)
    fail(new Error('down'))
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe(en.llc.orgChart.sidebar.itemsUnavailable)
    expect(wrapper.text()).not.toContain(en.llc.goals.noLinkedItems)
    tasks = () => Promise.resolve([])
    await clickRow('e')
    await flushPromises()
    expect(wrapper.text()).toContain(en.llc.goals.noLinkedItems)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('names the button that closes the panel', async () => {
    await show()
    await clickRow('d')
    await wrapper.get(`button[aria-label="${en.common.close}"]`).trigger('click')
    expect(panel().exists()).toBe(false)
  })
})
