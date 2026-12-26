// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * realtimeRemoteAudio (#23697): a blocked play() is told and retried, and a release ends both.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mockShowToast = vi.fn()
vi.mock('@autobot/ui', () => ({ useToast: () => ({ showToast: mockShowToast }) }))
vi.mock('@/i18n', () => ({ default: { global: { t: (key: string) => key } } }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), warn: vi.fn(), error: vi.fn() }),
}))

const mockPlay = vi.fn()
vi.stubGlobal('Audio', class {
  autoplay = false
  srcObject: unknown = null
  play = mockPlay
  pause = vi.fn()
})

import { playRemoteStream, releaseRemoteAudio } from '../realtimeRemoteAudio'

const stream = {} as MediaStream
const settle = () => new Promise((r) => setTimeout(r, 0))
const gesture = () => document.dispatchEvent(new Event('pointerdown'))

describe('realtimeRemoteAudio', () => {
  beforeEach(() => {
    releaseRemoteAudio()
    mockShowToast.mockClear()
    mockPlay.mockReset().mockResolvedValue(undefined)
    mockPlay.mockRejectedValueOnce(new DOMException('blocked', 'NotAllowedError'))
  })

  it('reports blocked playback and retries once on the next gesture', async () => {
    playRemoteStream(stream)
    await settle()

    expect(mockShowToast).toHaveBeenCalledWith('voice.tapToEnableAudio', 'info')
    gesture()
    gesture()
    expect(mockPlay).toHaveBeenCalledTimes(2)
  })

  it('does not retry a released stream', async () => {
    playRemoteStream(stream)
    await settle()

    releaseRemoteAudio()
    gesture()

    expect(mockPlay).toHaveBeenCalledOnce()
  })
})
