// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** A new admin page opens at the top; a query change on the same page keeps the scroll position (#20407). */
import { describe, it, expect, vi } from 'vitest'
import { nextTick, reactive } from 'vue'
import { mount } from '@vue/test-utils'

const { current } = vi.hoisted(() => ({ current: { route: null as null | { path: string; query: object } } }))
vi.mock('vue-router', () => ({ useRoute: () => current.route }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

import AdminLayout from '../AdminLayout.vue'

function mountScrolled() {
  current.route = reactive({ path: '/admin/users', query: {} })
  const wrapper = mount(AdminLayout, { global: { stubs: { PageHeader: true, 'router-view': true } } })
  wrapper.element.scrollTop = 120
  return wrapper
}

describe('AdminLayout scroll position', () => {
  it('goes back to the top on a new path', async () => {
    const wrapper = mountScrolled()
    current.route!.path = '/admin/mcp-servers'
    await nextTick()
    expect(wrapper.element.scrollTop).toBe(0)
  })

  it('stays where it is on a query change', async () => {
    const wrapper = mountScrolled()
    current.route!.query = { tab: 'audit' }
    await nextTick()
    expect(wrapper.element.scrollTop).toBe(120)
  })
})
