// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The wake word of hands-free mode (#20976) where speech goes as recorded clips. What is real and what is stood in
// for: voiceWakeWordHarness.ts.

import { describe, it, expect, vi } from 'vitest'

import {
  installWakeWordFakes,
  m,
  ws,
  settle,
  sentTexts,
  say,
  holdCheck,
} from './voiceWakeWordHarness'
import '@/i18n'
import { _resetForTests, useVoiceConversation } from '../useVoiceConversation'
import { WAKE_COMMAND_MS, wakeView } from '../voiceWakeGate'
import { setWakeWordOnly, wakeWordFor } from '../voiceWakePreference'

vi.mock('@/utils/ApiClient', async () => (await import('./voiceWakeWordHarness')).apiClientMock)
vi.mock('@/composables/bargeInMonitor', async () => (await import('./voiceWakeWordHarness')).bargeInMock)
vi.mock('@ricky0123/vad-web', async () => (await import('./voiceWakeWordHarness')).vadMock)
vi.mock('@/utils/buildAuthenticatedWsUrl', async () => (await import('./voiceWakeWordHarness')).wsUrlMock)
vi.mock('@/composables/localSpeech', async () => (await import('./voiceWakeWordHarness')).localSpeechMock)
vi.mock('@/composables/micCapture', async () => (await import('./voiceWakeWordHarness')).micCaptureMock)
vi.mock('@/composables/useVoiceOutput', async () => (await import('./voiceWakeWordHarness')).voiceOutputMock)
vi.mock('@/composables/voiceOutputNotices', async () => (await import('./voiceWakeWordHarness')).voiceNoticesMock)
vi.mock('@/composables/voiceTextLimit', async () => (await import('./voiceWakeWordHarness')).textLimitMock)
vi.mock('@/composables/usePreferences', async () => (await import('./voiceWakeWordHarness')).preferencesMock)
vi.mock('@/composables/useRealtimeVoice', async () => (await import('./voiceWakeWordHarness')).realtimeVoiceMock)
vi.mock('@/composables/useVoiceProfiles', async () => (await import('./voiceWakeWordHarness')).voiceProfilesMock)
vi.mock('@/utils/cancelOwnTurn', async () => (await import('./voiceWakeWordHarness')).cancelTurnMock)
vi.mock('@/stores/useChatStore', async () => (await import('./voiceWakeWordHarness')).chatStoreMock)
vi.mock('@/models/controllers', async () => (await import('./voiceWakeWordHarness')).chatControllerMock)

const { opening, listening, nowhere } = installWakeWordFakes({
  useVoiceConversation, _resetForTests, wakeWordFor, setWakeWordOnly, wakeView,
})

describe('over the clip path', () => {
  async function clips(): Promise<ReturnType<typeof useVoiceConversation>> {
    vi.stubGlobal('AudioWorkletNode', undefined)
    const voice = await opening()
    await vi.waitFor(() => expect(m.speechEnd).not.toBeNull())
    return voice
  }

  async function clip(text: string): Promise<void> {
    m.upload.mockResolvedValueOnce({ text, notice: null })
    m.speechStart!()
    m.speechEnd!(new Float32Array(16))
    await settle()
  }

  const queued = { tone: 'info', messageKey: 'transcriber.queued.background', recordingId: 41 }

  it('shows no link or notice for a long clip that still needed the wake word', async () => {
    const voice = await clips()
    m.upload.mockResolvedValueOnce({ text: '', notice: queued })

    m.speechStart!()
    m.speechEnd!(new Float32Array(16))
    await settle()

    expect(voice.transcriptionNotices.value).toEqual([])
  })

  it('says what went wrong with a clip that still needed the wake word, which is not to be saved', async () => {
    const voice = await clips()
    const refused = { tone: 'error', messageKey: 'transcriber.queued.tooLongUnkept', recordingId: null }
    m.upload.mockResolvedValueOnce({ text: '', notice: refused })

    m.speechStart!()
    m.speechEnd!(new Float32Array(16))
    await settle()

    expect(voice.transcriptionNotices.value).toEqual([refused])
    expect(m.upload.mock.calls[0][3]).toEqual(expect.objectContaining({ unkept: true }))
  })

  it('does not have a clip saved whose open time another one used up before it was sent', async () => {
    await clips()
    await clip('hey autobot.')
    let transcribed: (answer: unknown) => void = () => undefined
    m.upload.mockImplementationOnce(() => new Promise((done) => { transcribed = done }))
    m.upload.mockResolvedValueOnce({ text: '', notice: null })
    m.speechStart!()
    m.speechEnd!(new Float32Array(16))
    m.speechStart!() // begun while the next message is still open
    m.speechEnd!(new Float32Array(16))

    transcribed({ text: 'what is the time', notice: null })
    await settle()

    expect(m.upload.mock.calls[2][3]).toEqual(expect.objectContaining({ unkept: true }))
  })

  it('shows the link for a long clip that needed no wake word', async () => {
    const voice = await clips()
    await clip('hey autobot.')
    m.upload.mockResolvedValueOnce({ text: '', notice: queued })

    m.speechStart!()
    m.speechEnd!(new Float32Array(16))
    await settle()

    expect(voice.transcriptionNotices.value).toEqual([queued])
  })

  it('takes a clip begun while the phrase was checked, however long it lasts', async () => {
    await clips()
    const answer = holdCheck('')
    await clip('hey autobot.')

    m.speechStart!()
    await answer()
    await vi.advanceTimersByTimeAsync(WAKE_COMMAND_MS + 1)
    m.upload.mockResolvedValueOnce({ text: 'what is the time', notice: null })
    m.speechEnd!(new Float32Array(16))
    await settle()

    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('keeps a clip that ends while a check is running', async () => {
    await clips()
    const answer = holdCheck('')
    await clip('hey autobot.')
    await clip('what is the time')

    await answer()

    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('leaves a new conversation\'s clips alone when an old check settles', async () => {
    const voice = await clips()
    const answer = holdCheck('hello')
    await clip('hey autobot hello')
    voice.deactivate()
    await voice.activate()
    await vi.waitFor(() => expect(m.detectors).toBe(2))
    m.upload.mockImplementationOnce(() => new Promise(() => undefined))
    await clip('still being transcribed')
    await clip('kept for later')
    const uploads = m.upload.mock.calls.length

    await answer()

    expect(m.upload.mock.calls.length).toBe(uploads)
  })

  it('takes up a clip kept while the live channel\'s words were still being checked', async () => {
    await listening()
    const answer = holdCheck('')
    await say(1, 'Hey AutoBot.')
    ws().end(1008)
    await vi.waitFor(() => expect(m.speechEnd).not.toBeNull())
    await clip('what is the time')
    expect(m.upload).not.toHaveBeenCalled()

    await answer()

    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('sends what follows the wake word, and drops the rest', async () => {
    const voice = await clips()

    await clip('my private words')
    nowhere(voice, 'private')
    await clip('hey autobot hello')

    expect(sentTexts()).toEqual(['hello'])
  })
})
