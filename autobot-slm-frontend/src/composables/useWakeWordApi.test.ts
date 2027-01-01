// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #20976 - each wake word call reaches its route on the SLM. */

import { describe, it, expect, vi } from 'vitest'
import slmApiClient from '@/utils/ApiClient'
import { useWakeWordApi } from './useWakeWordApi'

vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({})),
    post: vi.fn(() => Promise.resolve({})),
    put: vi.fn(() => Promise.resolve({})),
    delete: vi.fn(() => Promise.resolve({})),
  },
}))

describe('useWakeWordApi', () => {
  it('reaches every route', async () => {
    const api = useWakeWordApi()

    await api.getWords()
    await api.getConfig()
    await api.addWord('computer')
    await api.removeWord('hey autobot')
    await api.saveConfig({ confidence_threshold: 0.5, cooldown_seconds: 1 })
    await api.setEnabled(true)
    await api.setEnabled(false)

    expect(slmApiClient.get).toHaveBeenCalledWith('/wake_word/words')
    expect(slmApiClient.get).toHaveBeenCalledWith('/wake_word/config')
    expect(slmApiClient.post).toHaveBeenCalledWith('/wake_word/words', { wake_word: 'computer' })
    expect(slmApiClient.delete).toHaveBeenCalledWith('/wake_word/words/hey%20autobot')
    expect(slmApiClient.put).toHaveBeenCalledWith('/wake_word/config', { confidence_threshold: 0.5, cooldown_seconds: 1 })
    expect(slmApiClient.post).toHaveBeenCalledWith('/wake_word/enable')
    expect(slmApiClient.post).toHaveBeenCalledWith('/wake_word/disable')
  })
})
