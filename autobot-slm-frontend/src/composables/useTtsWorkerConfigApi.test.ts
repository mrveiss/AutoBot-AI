// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #23316 - the TTS worker config composable routes through the canonical
 * `slmApiClient`: endpoints relative to the API base, parsed JSON returned directly.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'

const mockGet = vi.fn()
const mockPut = vi.fn()
const mockPost = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: (...args: unknown[]) => mockGet(...args),
    put: (...args: unknown[]) => mockPut(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}))

import { useTtsWorkerConfigApi } from './useTtsWorkerConfigApi'

describe('useTtsWorkerConfigApi', () => {
  beforeEach(() => {
    mockGet.mockReset()
    mockPut.mockReset()
    mockPost.mockReset()
  })

  it('getConfig GETs /settings/admin/tts-worker and returns the parsed body', async () => {
    const body = { config: { watermark_enabled: true } }
    mockGet.mockResolvedValue(body)

    expect(await useTtsWorkerConfigApi().getConfig()).toEqual(body)
    expect(mockGet).toHaveBeenCalledWith('/settings/admin/tts-worker')
  })

  it('saveConfig PUTs the config to /settings/admin/tts-worker', async () => {
    mockPut.mockResolvedValue({ config: { watermark_enabled: true }, message: 'saved' })

    await useTtsWorkerConfigApi().saveConfig({ watermark_enabled: true })

    expect(mockPut).toHaveBeenCalledWith('/settings/admin/tts-worker', { watermark_enabled: true })
  })

  it('applyToNodes POSTs to /apply, every node when none are named', async () => {
    mockPost.mockResolvedValue({ success: true, message: 'ok', node_count: 1 })

    await useTtsWorkerConfigApi().applyToNodes()
    await useTtsWorkerConfigApi().applyToNodes(['n1'])

    expect(mockPost).toHaveBeenNthCalledWith(1, '/settings/admin/tts-worker/apply', { node_ids: null })
    expect(mockPost).toHaveBeenNthCalledWith(2, '/settings/admin/tts-worker/apply', { node_ids: ['n1'] })
  })
})
