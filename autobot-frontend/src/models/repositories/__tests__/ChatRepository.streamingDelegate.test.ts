// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #22388: the repository has no streaming send of its own; it hands the call to `apiClient`.
 */
import { describe, expect, it, vi } from 'vitest'

import apiClient from '@/utils/ApiClient'

import { ChatRepository } from '../ChatRepository'

describe('ChatRepository.sendStreamingMessage (#22388)', () => {
  it('delegates to the one streaming send', async () => {
    const send = vi.spyOn(apiClient, 'sendStreamingMessage').mockResolvedValue()
    const onChunk = vi.fn()

    await new ChatRepository().sendStreamingMessage('hello', 'chat-1', onChunk)

    expect(send).toHaveBeenCalledWith('hello', 'chat-1', onChunk)
  })
})
