// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #22312: the host list is asked for with the chat the picker is in, read on every load. */
import { describe, it, expect, vi } from 'vitest'
import { ref } from 'vue'

const loadInfra = vi.fn(async (_chatId?: string) => {})
const infra = ref([{ id: 's1', name: 'Mine', host: 'mine.example.test', chatId: 'chat-a', capabilities: ['vnc'] }])
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }))
vi.mock('@/composables/useHostSelection', () => ({
  useHostSelection: () => ({ hosts: infra, loading: ref(false), error: ref(null), loadHosts: loadInfra })
}))

import { useHostSelector } from '../useHostSelector'

describe('host list chat', () => {
  it('follows a chat switch and keeps the host-to-chat tag', async () => {
    const chat = ref<string | undefined>('chat-a')
    const sel = useHostSelector({ requiredCapability: 'vnc', chatId: () => chat.value })
    await sel.loadHosts()
    chat.value = 'chat-b'
    await sel.loadHosts()
    expect(loadInfra.mock.calls.map((c) => c[0])).toEqual(['chat-a', 'chat-b'])
    expect(sel.hosts.value[0].chatId).toBe('chat-a')
  })
})
