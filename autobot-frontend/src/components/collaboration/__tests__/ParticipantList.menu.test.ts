// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #24015: the role menu floats over the rows. An open menu inside a row of a fixed slot was covered by the next row,
 * which took its clicks. jsdom does no layout, so these read what takes the menu out of the flow and above the rows.
 */
import { beforeAll, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import i18n from '@/i18n'
import en from '@/i18n/locales/en.json'

vi.mock('@/composables/useSessionCollaboration', () => ({
  useSessionCollaboration: () => ({
    sessionPresence: ref(['me', 'u1', 'u2'].map((userId) => ({ userId, username: userId, status: 'online' }))),
    myPresence: ref({ userId: 'me' }),
    isConnected: ref(true),
  }),
}))
vi.mock('@/stores/useChatStore', () => ({
  useChatStore: () => ({ currentSession: { id: 's1', owner: { id: 'me' } } }),
}))
vi.mock('@/services/api', () => ({
  apiService: { getSessionParticipants: vi.fn().mockResolvedValue({ participants: [] }) },
}))

import ParticipantList from '../ParticipantList.vue'

const SLOT = 140

beforeAll(() => {
  i18n.global.setLocaleMessage('en', en as never)
  i18n.global.locale.value = 'en'
})

async function list() {
  const wrapper = mount(ParticipantList, {
    props: { allowManagement: true },
    global: { plugins: [i18n] },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}

type List = Awaited<ReturnType<typeof list>>
const rows = (w: List) => w.findAll('.participant-item')
const badge = (w: List, i: number) => rows(w)[i].get('button.role-badge')
const slots = (w: List) => (rows(w)[0].element.parentElement?.closest('[style*="height"]') as HTMLElement).style.height

describe('the role menu of a participant (#24015)', () => {
  it('floats above the rows, and its row is raised over the next one', async () => {
    const wrapper = await list()
    await badge(wrapper, 1).trigger('click')
    expect(wrapper.get('[role="menu"]').classes()).toEqual(expect.arrayContaining(['absolute', 'top-full', 'z-10']))
    expect(rows(wrapper).map((row) => row.classes('z-10'))).toEqual([false, true, false])
    expect(slots(wrapper)).toBe(`${3 * SLOT}px`)
    wrapper.unmount()
  })

  it('makes room below the last row', async () => {
    const wrapper = await list()
    await badge(wrapper, 2).trigger('click')
    expect(slots(wrapper)).toBe(`${4 * SLOT}px`)
    wrapper.unmount()
  })

  it('keeps open while the focus is in it, and closes when the focus moves on', async () => {
    const wrapper = await list()
    await badge(wrapper, 1).trigger('click')
    const items = wrapper.findAll('[role="menuitem"]')
    ;(badge(wrapper, 1).element as HTMLElement).focus()
    ;(items[0].element as HTMLElement).focus()
    await flushPromises()
    expect(wrapper.find('[role="menu"]').exists()).toBe(true)
    ;(badge(wrapper, 2).element as HTMLElement).focus()
    await flushPromises()
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('closes on Escape and gives the focus back to its badge', async () => {
    const wrapper = await list()
    await badge(wrapper, 1).trigger('click')
    await wrapper.get('[role="menuitem"]').trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    expect(document.activeElement).toBe(badge(wrapper, 1).element)
    wrapper.unmount()
  })
})
