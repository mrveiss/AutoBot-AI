// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #12703: a routine's Edit, Pause/Resume and Archive are the row's menu.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseDropdownMenu, type MenuItem } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const patch = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn(), patch, delete: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import RoutinesView from '../RoutinesView.vue'

const ROUTINE = {
  id: 'r1', company_id: 'c1', name: 'Daily digest', description: null, cron_schedule: '0 9 * * 1-5',
  assignee_agent_id: null, status: 'active', produces: 'new_work_item', work_item_template: null, last_fired_at: null,
}
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
let status = 'active'

enableAutoUnmount(afterEach)

beforeEach(() => {
  status = 'active'
  patch.mockReset().mockResolvedValue(ROUTINE)
  get.mockReset().mockImplementation(async (url: string) => (url.includes('/routines') ? [{ ...ROUTINE, status }] : []))
})

async function mountMenu() {
  const wrapper = mount(RoutinesView, { props: { companyId: 'c1' }, global: { plugins: [i18n] } })
  await flushPromises()
  const menu = wrapper.findComponent(BaseDropdownMenu)
  return { wrapper, menu, items: () => (menu.props('items') as MenuItem[]).map(i => i.label) }
}

describe('RoutinesView row menu (#12703)', () => {
  it.each([
    ['active', en.llc.routines.pause],
    ['paused', en.llc.routines.resume],
  ])('offers for a routine that is %s only what can be done with it', async (state, toggle) => {
    status = state
    const { wrapper, items } = await mountMenu()

    expect(items()).toEqual([en.llc.routines.edit, toggle, en.llc.routines.archive])
    expect(wrapper.get('[data-row-control="menu:r1"]').attributes('aria-label')).toContain('Daily digest')
  })

  it('pauses the routine from the menu, and does nothing for a key it does not offer', async () => {
    const { menu } = await mountMenu()

    menu.vm.$emit('select', 'unknown')
    await flushPromises()
    expect(patch).not.toHaveBeenCalled()

    menu.vm.$emit('select', 'toggle')
    await flushPromises()
    expect(patch).toHaveBeenCalledTimes(1)
  })
})
