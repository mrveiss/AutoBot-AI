// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Every microphone capture asks for the browser's echo cancellation, noise suppression and gain control,
 * unless the user turned them off; what was applied is logged once; no capture bypasses the helper (#23312).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { info } = vi.hoisted(() => ({ info: vi.fn() }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), info, warn: vi.fn(), error: vi.fn() }),
}))

const ON = { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
const OFF = { echoCancellation: false, noiseSuppression: false, autoGainControl: false }

function fakeStream(settings: MediaTrackSettings) {
  const track = { getSettings: () => settings, stop: vi.fn() }
  return { getAudioTracks: () => [track], getTracks: () => [track] }
}

let getUserMedia: ReturnType<typeof vi.fn>

/** A fresh module: its preference is read from storage at load, and its log-once flag starts clear. */
async function freshCapture() {
  vi.resetModules()
  return import('@/composables/micCapture')
}

describe('openMicStream', () => {
  beforeEach(() => {
    localStorage.clear()
    info.mockClear()
    getUserMedia = vi.fn().mockResolvedValue(fakeStream({ ...ON }))
    Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia }, configurable: true })
  })
  afterEach(() => localStorage.clear())

  it('requests all three processing stages by default', async () => {
    const { openMicStream } = await freshCapture()
    await openMicStream()
    expect(getUserMedia).toHaveBeenCalledWith({ audio: ON })
  })

  it('the setting turns them off, and the choice survives a reload', async () => {
    const first = await freshCapture()
    first.setMicAudioProcessing(false)
    const reloaded = await freshCapture()
    expect(reloaded.micAudioProcessing.value).toBe(false)
    await reloaded.openMicStream()
    expect(getUserMedia).toHaveBeenCalledWith({ audio: OFF })
  })

  it('logs what the browser applied, once per session', async () => {
    getUserMedia.mockResolvedValue(fakeStream({ echoCancellation: true, noiseSuppression: false, autoGainControl: true }))
    const { openMicStream } = await freshCapture()
    await openMicStream()
    await openMicStream()
    expect(info).toHaveBeenCalledTimes(1)
    expect(info).toHaveBeenCalledWith('Microphone audio processing', {
      requested: true,
      echoCancellation: true,
      noiseSuppression: false,
      autoGainControl: true,
    })
  })

  it('a stream without readable track settings is still returned, unlogged', async () => {
    const bare = { getTracks: () => [] }
    getUserMedia.mockResolvedValue(bare)
    const { openMicStream } = await freshCapture()
    expect(await openMicStream()).toBe(bare)
    expect(info).not.toHaveBeenCalled()
  })
})

describe('no capture bypasses the helper', () => {
  const sources = import.meta.glob(
    ['../../**/*.{ts,vue,js}', '!../../**/__tests__/**', '!../../**/*.{test,spec}.*', '!../../**/*.stories.*'],
    { query: '?raw', import: 'default', eager: true },
  ) as Record<string, string>

  it('audio getUserMedia is called only in micCapture.ts', () => {
    expect(Object.keys(sources).length).toBeGreaterThan(100) // the glob reached the source tree
    const offenders = Object.entries(sources)
      .filter(([path]) => !path.endsWith('/composables/micCapture.ts'))
      .filter(([, text]) => /getUserMedia\(\s*\{[^}]*\baudio\b/.test(text))
      .map(([path]) => path)
    expect(offenders).toEqual([])
  })
})
