// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #22312: the picker asks for the hosts again when the chat changes, and clears a selection taken away. */
import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

const loadHosts = vi.fn(async () => {})
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: true }) }))
vi.mock('@/composables/useHostSelector', () => ({
  useHostSelector: () => ({ hosts: ref([]), loading: ref(false), error: ref(null), loadHosts, desktopVmHint: ref('') })
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }))

import HostSelector from '../HostSelector.vue'

describe('HostSelector chat switch', () => {
  it('reloads on a chat change and follows a cleared model value', async () => {
    const wrapper = mount(HostSelector, { props: { chatId: 'chat-a', modelValue: null } })
    await flushPromises()
    loadHosts.mockClear()
    await wrapper.setProps({ modelValue: { id: 's1', name: 'Mine', host: 'm' } })
    expect(wrapper.text()).toContain('Mine')
    await wrapper.setProps({ chatId: 'chat-b', modelValue: null })
    expect(loadHosts).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).not.toContain('Mine')
  })
})
