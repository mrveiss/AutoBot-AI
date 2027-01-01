// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))
vi.mock('@/config/ssot-config', () => ({ getBackendWsUrl: () => 'ws://test' }))

import { openVoiceAudioSocket } from '../voiceAudioSocket'
import { FakeAudioSocket } from './voiceAudioSocketFake'

const events = { ready: vi.fn(), message: vi.fn(), stalled: vi.fn(), closed: vi.fn() }
const second = () => new ArrayBuffer(32000)
const tenth = () => new ArrayBuffer(3200)

function open() {
  const channel = openVoiceAudioSocket({ language_hint: 'lv' }, events)
  const ws = FakeAudioSocket.last()
  ws.open()
  return { channel, ws }
}

describe('voiceAudioSocket (#22986)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    FakeAudioSocket.made = []
    vi.stubGlobal('WebSocket', FakeAudioSocket)
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('opens the route with the bearer subprotocol and sends start first', () => {
    const { ws } = open()

    expect(ws.url).toBe('ws://test/api/voice/stream/audio')
    expect(ws.protocols).toEqual(['bearer', 't'])
    expect(ws.sent).toEqual([
      { type: 'start', sample_rate: 16000, encoding: 'pcm_s16le', channels: 1, language_hint: 'lv' },
    ])
  })

  it('sends nothing before ready', () => {
    const { channel, ws } = open()

    channel.audio(tenth())
    channel.control({ type: 'reset' })

    expect(ws.sent).toHaveLength(1)
    expect(ws.frames).toHaveLength(0)
  })

  it('leaves out audio that arrives faster than it is spoken', () => {
    const { channel, ws } = open()
    ws.say({ type: 'ready' })

    for (let i = 0; i < 4; i++) channel.audio(second()) // what the page kept back may go at once
    channel.audio(tenth())
    channel.audio(tenth())
    expect(ws.frames).toHaveLength(4)
    expect(events.stalled).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(100)
    channel.audio(tenth())
    expect(ws.frames).toHaveLength(5)
  })

  it('drops audio while the connection does not keep up, and says so once', () => {
    const { channel, ws } = open()
    ws.say({ type: 'ready' })
    ws.bufferedAmount = 64000

    channel.audio(tenth())
    channel.audio(tenth())
    expect(ws.frames).toHaveLength(0)
    expect(events.stalled).toHaveBeenCalledTimes(1)

    ws.bufferedAmount = 0
    channel.audio(tenth())
    expect(ws.frames).toHaveLength(1)
  })

  it('gives up on a channel that never becomes ready', () => {
    open()

    vi.advanceTimersByTime(15000)

    expect(events.closed).toHaveBeenCalledExactlyOnceWith(1006, '')
  })

  it('reports nothing once closed by the page', () => {
    const { channel, ws } = open()
    ws.say({ type: 'ready' })

    channel.close()
    ws.say({ type: 'final', utterance: 1, text: 'late' })
    ws.end(1006)

    expect(events.message).not.toHaveBeenCalled()
    expect(events.closed).not.toHaveBeenCalled()
    expect(ws.closedWith).toBe(1000)
  })
})
