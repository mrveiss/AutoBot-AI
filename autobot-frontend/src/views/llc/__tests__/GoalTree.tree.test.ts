// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #23405: the goal tree on the kit BaseTree.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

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
const goal = (id: string, parent: string | null) => ({ id, parent_goal_id: parent, title: `Goal ${id}`, status: 'active' })
const goals = [goal('a', null), goal('b', 'a'), goal('c', 'b'), goal('d', null)]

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
  get.mockResolvedValue(goals)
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
    get.mockReturnValue(new Promise(() => {}))
    await show()
    expect(wrapper.text()).toContain(en.llc.goals.loading)
    wrapper.unmount()
    get.mockResolvedValue([])
    await show()
    expect(wrapper.find('[data-testid="goals-empty"]').exists()).toBe(true)
    expect(wrapper.find('[role="tree"]').exists()).toBe(false)
  })

  it('shows the error and loads on retry', async () => {
    get.mockRejectedValueOnce(new Error('goals are down'))
    await show()
    expect(wrapper.text()).toContain('goals are down')
    await wrapper.findAll('button').find((b) => b.text() === en.llc.goals.retry)!.trigger('click')
    await flushPromises()
    expect(row('a').exists()).toBe(true)
  })
})
