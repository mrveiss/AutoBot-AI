// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #22312: switching the chat never leaves the old chat's own host connected under the new one. */
import { describe, it, expect, vi } from 'vitest'
import { shallowMount } from '@vue/test-utils'

vi.mock('@/composables/usePermissions', () => ({ usePermissions: () => ({ holdsPermission: () => true }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }))

import ChatTabContent from '../ChatTabContent.vue'
import HostSelector from '@/components/ui/HostSelector.vue'
import DesktopInterface from '@/components/desktop/DesktopInterface.vue'

const host = { id: 's1', name: 'Mine', host: 'mine.example.test', capabilities: ['vnc'] }

async function pick(picked: Record<string, unknown>) {
  const wrapper = shallowMount(ChatTabContent, {
    props: { activeTab: 'novnc', currentSessionId: 'chat-a', novncUrl: '' },
    global: { mocks: { $t: (k: string) => k } }
  })
  wrapper.findComponent(HostSelector).vm.$emit('host-selected', picked)
  await wrapper.vm.$nextTick()
  return wrapper
}

describe('chat terminal host across a chat switch', () => {
  it("drops a chat's own SSH host under another chat, and keeps a general one", async () => {
    const wrapper = shallowMount(ChatTabContent, {
      props: { activeTab: 'terminal', currentSessionId: 'chat-a', novncUrl: '' },
      global: { mocks: { $t: (k: string) => k } }
    })
    const picker = () => wrapper.findComponent(HostSelector)
    picker().vm.$emit('host-selected', { ...host, capabilities: ['ssh'], chatId: 'chat-a' })
    await wrapper.vm.$nextTick()
    expect(picker().props('modelValue')).toMatchObject({ id: 's1' })
    await wrapper.setProps({ currentSessionId: 'chat-b' })
    expect(picker().props('modelValue')).toBeNull()

    picker().vm.$emit('host-selected', { ...host, capabilities: ['ssh'] })
    await wrapper.setProps({ currentSessionId: 'chat-c' })
    expect(picker().props('modelValue')).toMatchObject({ id: 's1' })
  })
})

describe('chat Desktop host across a chat switch', () => {
  it("drops a chat's own host under another chat", async () => {
    const wrapper = await pick({ ...host, chatId: 'chat-a' })
    expect(wrapper.findComponent(DesktopInterface).exists()).toBe(true)
    await wrapper.setProps({ currentSessionId: 'chat-b' })
    expect(wrapper.findComponent(DesktopInterface).exists()).toBe(false)
  })

  it('keeps a general host', async () => {
    const wrapper = await pick(host)
    await wrapper.setProps({ currentSessionId: 'chat-b' })
    expect(wrapper.findComponent(DesktopInterface).exists()).toBe(true)
  })
})
