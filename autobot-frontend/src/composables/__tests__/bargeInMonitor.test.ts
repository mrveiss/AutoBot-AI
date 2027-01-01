// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach } from 'vitest'

const m = vi.hoisted(() => ({
  open: vi.fn(),
  addModule: vi.fn(),
  port: null as { onmessage: ((event: { data: unknown }) => void) | null; postMessage: (message: unknown) => void } | null,
  asked: vi.fn(),
}))
vi.mock('@/composables/micCapture', () => ({ openMicStream: m.open }))

import { closeBargeInMonitor, listenPcm, openBargeInMonitor } from '../bargeInMonitor'

const track = { stop: vi.fn(), muted: false } as {
  stop: () => void
  muted: boolean
  onended?: () => void
  onmute?: () => void
  onunmute?: () => void
}
const open = () => openBargeInMonitor(() => 300, () => undefined)

describe('bargeInMonitor', () => {
  beforeEach(() => {
    closeBargeInMonitor()
    vi.clearAllMocks()
    track.muted = false
    m.open.mockResolvedValue({ getTracks: () => [track] })
    m.addModule.mockResolvedValue(undefined)
    vi.stubGlobal('AudioContext', class {
      sampleRate = 48000
      audioWorklet = { addModule: m.addModule }
      createMediaStreamSource = () => ({ connect: () => undefined })
      close = () => Promise.resolve()
    })
    vi.stubGlobal('AudioWorkletNode', class {
      port = { onmessage: null, postMessage: m.asked }
      constructor() { m.port = this.port }
      disconnect = () => undefined
    })
  })

  it('opens one microphone for two calls at once', async () => {
    await Promise.all([open(), open()])

    expect(m.open).toHaveBeenCalledTimes(1)
  })

  it('lets go of everything when the worklet cannot be loaded, and opens at the next call', async () => {
    m.addModule.mockRejectedValueOnce(new Error('no worklet'))

    await expect(open()).rejects.toThrow('no worklet')
    expect(track.stop).toHaveBeenCalled()
    await open()

    expect(m.open).toHaveBeenCalledTimes(2)
  })

  it('hands audio to who listens for it, and never reads a frame as a voice event (#22986)', async () => {
    const onVoice = vi.fn()
    const sink = vi.fn()
    const buffer = new ArrayBuffer(2)
    await openBargeInMonitor(() => 300, onVoice)
    listenPcm(sink)
    expect(m.asked).toHaveBeenLastCalledWith({ type: 'pcm', on: true, frameSamples: 1600 })

    m.port!.onmessage!({ data: { type: 'pcm', buffer } })
    expect(sink).toHaveBeenCalledWith(buffer)
    expect(onVoice).not.toHaveBeenCalled()
    m.port!.onmessage!({ data: { type: 'vad', speaking: true } })
    expect(onVoice).toHaveBeenCalledWith(true)

    listenPcm(null)
    expect(m.asked).toHaveBeenLastCalledWith({ type: 'pcm', on: false, frameSamples: 1600 })
  })

  it('closes a microphone that ends, tells who listens, and opens a new one next time (#22986)', async () => {
    const lost = vi.fn()
    await open()
    listenPcm(vi.fn(), lost)

    track.onended!()

    expect(lost).toHaveBeenCalledTimes(1)
    expect(track.stop).toHaveBeenCalled()
    await open()
    expect(m.open).toHaveBeenCalledTimes(2)
  })

  it('takes a microphone that gives no audio for gone (#22986)', async () => {
    const lost = vi.fn()
    await open()
    vi.useFakeTimers()
    listenPcm(vi.fn(), lost)

    vi.advanceTimersByTime(4000)
    m.port!.onmessage!({ data: { type: 'pcm', buffer: new ArrayBuffer(2) } })
    vi.advanceTimersByTime(4999)
    expect(lost).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)

    expect(lost).toHaveBeenCalledTimes(1)
    vi.useRealTimers()
  })

  it('takes a microphone that stays muted for gone, and not one muted for a moment (#22986)', async () => {
    const lost = vi.fn()
    await open()
    vi.useFakeTimers()
    listenPcm(null, lost) // watched without its audio

    track.muted = true
    track.onmute!()
    vi.advanceTimersByTime(4000)
    track.muted = false
    track.onunmute!()
    vi.advanceTimersByTime(10000)
    expect(lost).not.toHaveBeenCalled()
    track.muted = true
    track.onmute!()
    vi.advanceTimersByTime(5000)

    expect(lost).toHaveBeenCalledTimes(1)
    vi.useRealTimers()
  })

  it('waits once more when the computer slept through the wait (#22986)', async () => {
    const lost = vi.fn()
    await open()
    vi.useFakeTimers()
    listenPcm(vi.fn(), lost)

    vi.setSystemTime(Date.now() + 60000)
    vi.advanceTimersByTime(5000)
    expect(lost).not.toHaveBeenCalled()
    vi.advanceTimersByTime(5000)

    expect(lost).toHaveBeenCalledTimes(1)
    vi.useRealTimers()
  })

  it('asks the worklet for audio when somebody was listening before it opened (#22986)', async () => {
    listenPcm(vi.fn())

    await open()

    expect(m.asked).toHaveBeenLastCalledWith({ type: 'pcm', on: true, frameSamples: 1600 })
  })
})
