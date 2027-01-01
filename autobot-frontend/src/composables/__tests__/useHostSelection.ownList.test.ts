// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #22312: a picker asks with its chat, and no caller that names none can replace its list. */
import { describe, it, expect, vi } from 'vitest'

const asked: (Record<string, string> | undefined)[] = []
vi.mock('@/composables/api/useFetchEndpoint', async () => {
  const { ref } = await import('vue')
  return {
    useFetchEndpoint: (opts: { pickData: (raw: unknown) => unknown; onSuccess: (data: unknown) => void }) => ({
      loading: ref(false),
      load: async (query?: Record<string, string>) => {
        asked.push(query)
        const own = query?.chat_id ? [{ id: 'own', name: 'Own', host: 'o', chat_id: query.chat_id }] : []
        opts.onSuccess(opts.pickData({ hosts: [{ id: 'general', name: 'G', host: 'g' }, ...own] }))
      }
    })
  }
})

import { useHostSelection } from '../useHostSelection'

describe('host lists', () => {
  it('sends chat_id for a chat and nothing without one', async () => {
    const picker = useHostSelection({ ownList: true })
    await picker.loadHosts('chat-a')
    await useHostSelection().loadHosts()
    expect(asked).toEqual([{ chat_id: 'chat-a' }, undefined])
    expect(picker.hosts.value.map((h) => h.id)).toEqual(['general', 'own'])
    expect(picker.hosts.value[1].chatId).toBe('chat-a')
    expect(useHostSelection().hosts.value.map((h) => h.id)).toEqual(['general'])
  })
})
