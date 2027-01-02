// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #23316 - the TTS worker config composable routes through the canonical
 * `slmApiClient.call`, keyed by the generated contract path, and returns the
 * parsed body directly.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'

const mockCall = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  default: {
    call: (...args: unknown[]) => mockCall(...args),
  },
}))

import { REMOTE_EXEC_TIMEOUT_MS } from '@/constants/api-timeouts'
import { useTtsWorkerConfigApi } from './useTtsWorkerConfigApi'

describe('useTtsWorkerConfigApi', () => {
  beforeEach(() => {
    mockCall.mockReset()
  })

  it('getConfig GETs the tts-worker contract path and returns the parsed body', async () => {
    const body = { config: { watermark_enabled: true } }
    mockCall.mockResolvedValue(body)

    expect(await useTtsWorkerConfigApi().getConfig()).toEqual(body)
    expect(mockCall).toHaveBeenCalledWith('get', '/api/settings/admin/tts-worker')
  })

  it('saveConfig PUTs the config as the body', async () => {
    mockCall.mockResolvedValue({ config: { watermark_enabled: true }, message: 'saved' })

    await useTtsWorkerConfigApi().saveConfig({ watermark_enabled: true })

    expect(mockCall).toHaveBeenCalledWith('put', '/api/settings/admin/tts-worker', {
      body: { watermark_enabled: true },
    })
  })

  it('applyToNodes POSTs to /apply, every node when none are named', async () => {
    mockCall.mockResolvedValue({ success: true, message: 'ok', node_count: 1 })

    await useTtsWorkerConfigApi().applyToNodes()
    await useTtsWorkerConfigApi().applyToNodes(['n1'])

    expect(mockCall).toHaveBeenNthCalledWith(1, 'post', '/api/settings/admin/tts-worker/apply', {
      body: { node_ids: null },
      timeout: REMOTE_EXEC_TIMEOUT_MS,
    })
    expect(mockCall).toHaveBeenNthCalledWith(2, 'post', '/api/settings/admin/tts-worker/apply', {
      body: { node_ids: ['n1'] },
      timeout: REMOTE_EXEC_TIMEOUT_MS,
    })
  })
})
