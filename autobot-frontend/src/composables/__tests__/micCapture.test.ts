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
    Object.defineProperty(navigator, 'mediaDevices', {
      value: { getUserMedia },
      configurable: true,
    })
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
    getUserMedia.mockResolvedValue(
      fakeStream({ echoCancellation: true, noiseSuppression: false, autoGainControl: true }),
    )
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

  it('a switch flipped in another tab applies to the next capture here', async () => {
    const { openMicStream, micAudioProcessing } = await freshCapture()
    localStorage.setItem('autobot-mic-audio-processing', 'off') // the other tab's write
    window.dispatchEvent(
      new StorageEvent('storage', { key: 'autobot-mic-audio-processing', newValue: 'off' }),
    )
    expect(micAudioProcessing.value).toBe(false)
    await openMicStream()
    expect(getUserMedia).toHaveBeenCalledWith({ audio: OFF })
  })

  it('another tab clearing storage resets the switch to its default', async () => {
    localStorage.setItem('autobot-mic-audio-processing', 'off')
    const { micAudioProcessing } = await freshCapture()
    expect(micAudioProcessing.value).toBe(false)
    localStorage.clear() // the other tab's clear()
    window.dispatchEvent(new StorageEvent('storage', { key: null }))
    expect(micAudioProcessing.value).toBe(true)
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
    [
      '../../**/*.{ts,vue,js}',
      '!../../**/__tests__/**',
      '!../../**/*.{test,spec}.*',
      '!../../**/*.stories.*',
    ],
    { query: '?raw', import: 'default', eager: true },
  ) as Record<string, string>

  // Any call form counts (a constraints variable, nested braces, `?.(`): only a
  // literal video-only request, which opens no microphone, is let through.
  const VIDEO_ONLY = 'getUserMedia({ video: true })'
  // Vite keys each match by its shortest path from this file, so the helper beside `__tests__` is '../micCapture.ts'.
  const HELPER_KEY = '../micCapture.ts'
  const ANY_CALL = /getUserMedia(\?\.)?\(/ // no space before `(`: a prose mention `getUserMedia (#1059)` is not a call

  it('getUserMedia is called only in micCapture.ts, apart from video-only requests', () => {
    expect(Object.keys(sources).length).toBeGreaterThan(100) // the glob reached the source tree
    expect(sources).toHaveProperty([HELPER_KEY]) // the one exemption names a real key, the helper itself
    const offenders = Object.entries(sources)
      .filter(([path]) => path !== HELPER_KEY)
      .filter(([, text]) => ANY_CALL.test(text.split(VIDEO_ONLY).join('')))
      .map(([path]) => path)
    expect(offenders).toEqual([])
  })

  it('CONTROL: the matcher catches the forms a narrower pattern missed', () => {
    for (const call of [
      'md.getUserMedia(c)',
      'md.getUserMedia?.({ audio: true })',
      'md.getUserMedia({ video: { width: 1 }, audio: true })',
    ]) {
      expect(ANY_CALL.test(call.split(VIDEO_ONLY).join('')), call).toBe(true)
    }
    expect(ANY_CALL.test('cannot provide getUserMedia (#1059)')).toBe(false)
  })
})
