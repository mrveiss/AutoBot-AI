// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #12707: a list that did not load is not an empty list. Each view says the load failed and
// offers its empty state only after an answer with no rows.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import type { Component } from 'vue'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()
const route = { params: { companyId: 'c1' }, query: {} as Record<string, string> }

vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('@/plugins/api', () => ({
  useApiClient: () => ({ get, post, patch: vi.fn(), delete: vi.fn() }),
}))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/composables/collaboration/useCollaborationInvite', async () => {
  const { ref } = await import('vue')
  return {
    useCollaborationInvite: () => ({ users: ref([]), loading: ref(false), errorMessage: ref(''), fetchUsers: vi.fn() }),
  }
})

import CostDashboard from '../CostDashboard.vue'
import GanttTimelineView from '../GanttTimelineView.vue'
import MembersView from '../MembersView.vue'
import CompanyRolesView from '../CompanyRolesView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function show(view: Component) {
  const wrapper = mount(view, { global: { plugins: [i18n], stubs: { BaseModal: true } } })
  await flushPromises()
  return wrapper
}

const byId = (id: string) => `[data-testid="${id}"]`

describe('a failed load is not an empty list (#12707)', () => {
  beforeEach(() => {
    get.mockReset()
    get.mockRejectedValue(new Error('HTTP 503'))
    post.mockReset()
    route.query = {}
  })

  it('members: shows the error and keeps the add button in the header', async () => {
    const wrapper = await show(MembersView)
    expect(wrapper.text()).toContain(en.llcMembers.loadError)
    expect(wrapper.text()).not.toContain(en.llcMembers.empty)
    expect(wrapper.find(`.members-error [aria-label="${en.common.dismiss}"]`).exists()).toBe(false)
    expect(wrapper.find('.members-header button').exists()).toBe(true)
  })

  it('roles: shows the error and keeps the add button in the header', async () => {
    const wrapper = await show(CompanyRolesView)
    expect(wrapper.find('.roles-error').exists()).toBe(true)
    expect(wrapper.text()).not.toContain(en.llcRoles.empty)
    expect(wrapper.find('.roles-header button').exists()).toBe(true)

    get.mockResolvedValue([])
    await wrapper.find(byId('roles-retry')).trigger('click')
    await flushPromises()
    expect(wrapper.find('.roles-error').exists()).toBe(false)
    expect(wrapper.find(byId('roles-empty')).text()).toContain(en.llcRoles.empty)
  })

  it('roles: a failed create keeps the empty state, because the list itself did load', async () => {
    get.mockResolvedValue([])
    post.mockRejectedValue(new Error('HTTP 403'))
    const wrapper = await show(CompanyRolesView)
    const view = wrapper.vm as unknown as { newRoleName: string; createRole: () => Promise<void> }
    view.newRoleName = 'Head of Sales'
    await view.createRole()
    await flushPromises()
    expect(wrapper.find('.roles-error').text()).toContain('HTTP 403')
    expect(wrapper.find(byId('roles-empty')).exists()).toBe(true)
    expect(wrapper.find('.roles-header button').exists()).toBe(false)
  })

  it('costs: says the totals are incomplete and does not claim there is no spend', async () => {
    const wrapper = await show(CostDashboard)
    expect(wrapper.find(byId('cost-load-error')).text()).toContain(en.llc.cost.loadFailed)
    expect(wrapper.find('.summary-cards').text()).not.toContain('$0.0000')
    expect(wrapper.find(byId('cost-events-empty')).exists()).toBe(false)
    expect(wrapper.find(byId('cost-no-dated-events')).exists()).toBe(false)

    get.mockResolvedValue([])
    await wrapper.find(`${byId('cost-load-error')} button`).trigger('click')
    await flushPromises()
    expect(wrapper.find(byId('cost-load-error')).exists()).toBe(false)
    expect(wrapper.find(byId('cost-events-empty')).exists()).toBe(true)
  })

  it('timeline: reports a failed timeline, and Retry loads it again', async () => {
    const projects = [{ id: 'p1', name: 'Project 1' }]
    get.mockImplementation((url: string) =>
      url.endsWith('/projects') ? Promise.resolve(projects) : Promise.reject(new Error('HTTP 503')),
    )
    const wrapper = await show(GanttTimelineView)
    expect(wrapper.find(byId('gantt-load-error')).text()).toContain(en.llc.gantt.loadFailed)
    expect(wrapper.find(byId('gantt-empty')).exists()).toBe(false)

    get.mockImplementation((url: string) =>
      Promise.resolve(url.endsWith('/projects') ? projects : { project_id: 'p1', items: [], edges: [] }),
    )
    await wrapper.find(`${byId('gantt-load-error')} button`).trigger('click')
    await flushPromises()
    expect(wrapper.find(byId('gantt-load-error')).exists()).toBe(false)
    expect(wrapper.find(byId('gantt-empty')).text()).toContain(en.llc.gantt.noItems)
  })

  it('timeline: showing the whole company clears the error of the board view', async () => {
    route.query = { board: 'b1' }
    let timelineFails = true
    get.mockImplementation((url: string) => {
      if (url.endsWith('/boards/b1')) return Promise.resolve({ project_id: 'p1', name: 'Sprint 3' })
      if (url.endsWith('/boards/b1/items')) return Promise.resolve({ columns: [] })
      if (url.endsWith('/projects')) return Promise.resolve([{ id: 'p1', name: 'Project 1' }])
      return timelineFails ? Promise.reject(new Error('HTTP 503')) : Promise.resolve({ items: [], edges: [] })
    })
    const wrapper = await show(GanttTimelineView)
    expect(wrapper.find(byId('gantt-load-error')).text()).toContain(en.llc.gantt.loadFailed)

    timelineFails = false
    await wrapper.find('.gantt-scope-clear').trigger('click')
    await flushPromises()
    expect(wrapper.find(byId('gantt-load-error')).exists()).toBe(false)
    expect(wrapper.find(byId('gantt-empty')).exists()).toBe(true)
  })

  it('timeline: showing the whole company loads the project list again when that is what failed', async () => {
    route.query = { board: 'b1' }
    let projectsFail = true
    get.mockImplementation((url: string) => {
      if (url.endsWith('/boards/b1')) return Promise.resolve({ project_id: 'p1', name: 'Sprint 3' })
      if (url.endsWith('/boards/b1/items')) return Promise.resolve({ columns: [] })
      if (url.endsWith('/timeline')) return Promise.resolve({ items: [], edges: [] })
      return projectsFail ? Promise.reject(new Error('HTTP 503')) : Promise.resolve([{ id: 'p1', name: 'Project 1' }])
    })
    const wrapper = await show(GanttTimelineView)
    expect(wrapper.find(byId('gantt-load-error')).exists()).toBe(true)

    projectsFail = false
    let answer = () => {}
    const answered = get.getMockImplementation()!
    get.mockImplementation((url: string) =>
      url.endsWith('/projects') ? new Promise((resolve) => { answer = () => resolve(answered(url)) }) : answered(url),
    )
    await wrapper.find('.gantt-scope-clear').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(en.llc.gantt.loading)
    answer()
    await flushPromises()
    expect(wrapper.find(byId('gantt-empty')).text()).toContain(en.llc.gantt.noItems)
    expect(wrapper.text()).not.toContain(en.llc.gantt.noProjects)
  })

  it('timeline: a failed board filter says that it is not applied', async () => {
    route.query = { board: 'b1' }
    get.mockImplementation((url: string) => {
      if (url.includes('/boards/')) return Promise.reject(new Error('HTTP 404'))
      if (url.endsWith('/projects')) return Promise.resolve([{ id: 'p1', name: 'Project 1' }])
      return Promise.resolve({ items: [], edges: [] })
    })
    const wrapper = await show(GanttTimelineView)
    expect(wrapper.find(byId('gantt-load-error')).text()).toContain(en.llc.gantt.scopeLoadFailed)
    expect(wrapper.find(byId('gantt-empty')).exists()).toBe(true)
  })

  it('timeline: a company with no projects stops loading and says so', async () => {
    get.mockResolvedValue([])
    const wrapper = await show(GanttTimelineView)
    expect(wrapper.text()).not.toContain(en.llc.gantt.loading)
    expect(wrapper.find(byId('gantt-empty')).text()).toContain(en.llc.gantt.noProjects)
  })
})
