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

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'c1' }, query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('@/plugins/api', () => ({
  useApiClient: () => ({ get, post: vi.fn(), patch: vi.fn(), delete: vi.fn() }),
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
import RolesView from '../RolesView.vue'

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
  })

  it('members: shows the error and keeps the add button in the header', async () => {
    const wrapper = await show(MembersView)
    expect(wrapper.text()).toContain(en.llcMembers.loadError)
    expect(wrapper.find(byId('members-empty')).exists()).toBe(false)
    expect(wrapper.find('.members-header button').exists()).toBe(true)
  })

  it('roles: shows the error and keeps the add button in the header', async () => {
    const wrapper = await show(RolesView)
    expect(wrapper.find('.roles-error').exists()).toBe(true)
    expect(wrapper.find(byId('roles-empty')).exists()).toBe(false)
    expect(wrapper.find('.roles-header button').exists()).toBe(true)
  })

  it('costs: says the totals are incomplete and does not claim there is no spend', async () => {
    const wrapper = await show(CostDashboard)
    expect(wrapper.find(byId('cost-load-error')).text()).toContain(en.llc.cost.loadFailed)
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

  it('timeline: a company with no projects stops loading and says so', async () => {
    get.mockResolvedValue([])
    const wrapper = await show(GanttTimelineView)
    expect(wrapper.text()).not.toContain(en.llc.gantt.loading)
    expect(wrapper.find(byId('gantt-empty')).text()).toContain(en.llc.gantt.noProjects)
  })
})
