// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24369: the list showed only its first rows when the participants arrived after it was mounted.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import ParticipantList from '../ParticipantList.vue'

const sessionPresence = ref<{ userId: string; username: string; status: string }[]>([])
const getSessionParticipants = vi.fn()

vi.mock('@/composables/useSessionCollaboration', () => ({
  useSessionCollaboration: () => ({ sessionPresence, myPresence: ref(null), isConnected: ref(true) }),
}))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ currentSession: { id: 's1' } }) }))
vi.mock('@/services/api', () => ({
  apiService: { getSessionParticipants: (...args: unknown[]) => getSessionParticipants(...args) },
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: {} }, missingWarn: false, fallbackWarn: false })

describe('ParticipantList with participants that arrive after mounting (#24369)', () => {
  beforeEach(() => {
    sessionPresence.value = []
    getSessionParticipants.mockResolvedValue({ participants: [] })
  })

  it('shows every participant, at any length', async () => {
    const wrapper = mount(ParticipantList, { global: { plugins: [i18n] } })
    await flushPromises()

    sessionPresence.value = Array.from({ length: 30 }, (_, i) => ({ userId: `u${i}`, username: `user ${i}`, status: 'online' }))
    await flushPromises()

    const rows = wrapper.findAll('.participant-item')
    expect(rows).toHaveLength(30)
    expect(rows.at(-1)?.text()).toContain('user 29')
    expect(rows.every((row) => !row.attributes('style')?.includes('translateY'))).toBe(true)
  })
})
