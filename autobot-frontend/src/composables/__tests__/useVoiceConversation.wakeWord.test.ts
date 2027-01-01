// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The wake word of hands-free mode (#20976). The conversation, the turn hold, the gate and the channel's client are
// real; the API, the server's socket, the microphone, the detector, the upload, speech output and the chat are stood
// in for.
// The clip path: useVoiceConversation.wakeWordClips.test.ts. Shared fakes: voiceWakeWordHarness.ts.

import { describe, it, expect, vi } from 'vitest'

import {
  installWakeWordFakes,
  m,
  chatMessages,
  recognisers,
  ws,
  settle,
  sentTexts,
  endReply,
  begin,
  stop,
  final,
  say,
  STATUS,
  holdCheck,
} from './voiceWakeWordHarness'
import i18n from '@/i18n'
import { _resetForTests, useVoiceConversation } from '../useVoiceConversation'
import { WAKE_COMMAND_MS, WAKE_FOLLOWUP_MS, wakeView } from '../voiceWakeGate'
import { setWakeWordOnly, wakeWordFor, wakeWordOnly } from '../voiceWakePreference'
import { TURN_HOLD_MS } from '../turnHold'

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

const { listening, nowhere } = installWakeWordFakes({
  useVoiceConversation, _resetForTests, wakeWordFor, setWakeWordOnly, wakeView,
})

const session = (key: string) => i18n.global.t(`chat.voice.session.${key}`)
const CHECK = '/api/wake_word/check'
const checks = () => m.call.mock.calls.filter((call) => call[1] === CHECK).map((call) => call[2].body.text)
/** Past the echo cooldown that follows a reply. */
const quiet = () => vi.advanceTimersByTimeAsync(2000)

/** The reply to what was just sent ends. */
async function replyEnds(): Promise<void> {
  endReply()
  await settle()
  await quiet()
}

describe('the switch off', () => {
  it('is off until a person turns it on, and is each person\'s own', () => {
    localStorage.clear()
    wakeWordFor('first')
    expect(wakeWordOnly.value).toBe(false)
    setWakeWordOnly(true)
    wakeWordFor('second')
    expect(wakeWordOnly.value).toBe(false)
    wakeWordFor('first')
    expect(wakeWordOnly.value).toBe(true)
  })

  it('sends every utterance and asks the server nothing about wake words', async () => {
    setWakeWordOnly(false)
    await listening()

    await say(1, 'what is the time')

    expect(sentTexts()).toEqual(['what is the time'])
    expect(m.call.mock.calls.filter((call) => call[1] === CHECK || call[1] === STATUS)).toEqual([])
    expect(wakeView.value).toBeNull()
  })

  it('plays no part in full-duplex', async () => {
    await listening('full-duplex')

    await say(1, 'what is the time')

    expect(sentTexts()).toEqual(['what is the time'])
    expect(checks()).toEqual([])
  })
})

describe('waiting for the wake word', () => {
  it('names the words, and sends what follows one of them', async () => {
    const voice = await listening()
    expect(wakeView.value).toEqual({ kind: 'waiting', words: ['hey autobot'], ignored: false })
    expect(voice.stateLabel.value).toBe(session('waitingForWakeWord'))

    await say(1, 'Hey AutoBot, what is the time?')

    expect(sentTexts()).toEqual(['what is the time?'])
    expect(m.call).toHaveBeenCalledWith('get', STATUS, { query: { wake_words: true } })
    expect(recognisers).not.toHaveBeenCalled()
  })

  it('drops the text of an utterance without it everywhere', async () => {
    const voice = await listening()

    begin(1)
    ws().say({ type: 'partial', utterance: 1, text: 'my private words' })
    expect(voice.currentTranscript.value).toBe('')
    stop(1)
    expect(voice.state.value).toBe('listening')
    final(1, 'my private words')
    await settle()

    nowhere(voice, 'private')
    expect(wakeView.value).toEqual({ kind: 'waiting', words: ['hey autobot'], ignored: true })
    expect(voice.state.value).toBe('listening')
  })

  it('takes the next utterance as the message after the wake word alone, for a limited time', async () => {
    await listening()

    await say(1, 'Hey AutoBot.')
    expect(sentTexts()).toEqual([])
    expect(wakeView.value).toEqual({ kind: 'open' })

    await say(2, 'what is the time')
    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('goes back to waiting when no message follows in time', async () => {
    const voice = await listening()
    await say(1, 'Hey AutoBot.')
    await vi.advanceTimersByTimeAsync(WAKE_COMMAND_MS)

    await say(2, 'what is the time')

    nowhere(voice, 'time')
  })

  it('does not lose the message said while the wake word alone is still being checked', async () => {
    await listening()
    const answer = holdCheck('')

    await say(1, 'Hey AutoBot.')
    await say(2, 'what is the time')
    expect(sentTexts()).toEqual([])
    await answer()

    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('needs no wake word for the rest of a sentence it let through', async () => {
    await listening()

    await say(1, 'hey autobot turn on the lights and')
    expect(sentTexts()).toEqual([])
    await say(2, 'close the door')

    expect(sentTexts()).toEqual(['turn on the lights and close the door'])
    expect(checks()).toHaveLength(2) // the rest is looked at only for a wake word it begins with
  })
})

describe('what counts as being addressed', () => {
  it('sends nothing for a phrase inside a sentence, and does not open for it', async () => {
    await listening()

    await say(1, 'I told him hey autobot can do it')
    expect(wakeView.value).toEqual({ kind: 'waiting', words: ['hey autobot'], ignored: true })
    await say(2, 'what is next')

    expect(sentTexts()).toEqual([])
  })

  it('does not send a bystander\'s words once the chat of a held message has moved on', async () => {
    await listening()
    await say(1, 'hey autobot hello')
    await replyEnds()
    await say(2, 'hey autobot remind me to')
    chatMessages.push({ id: 'u1', sender: 'user', content: 'typed', timestamp: new Date() })

    await say(3, 'somebody else talking')
    await vi.advanceTimersByTimeAsync(TURN_HOLD_MS)

    expect(sentTexts()).toEqual(['hello'])
    expect(checks()).toContain('somebody else talking')
  })

  it('takes a message begun while the phrase was checked, however long it lasts', async () => {
    await listening()
    const answer = holdCheck('')
    await say(1, 'Hey AutoBot.')

    begin(2)
    await answer()
    await vi.advanceTimersByTimeAsync(WAKE_COMMAND_MS + 1)
    stop(2)
    final(2, 'what is the time')
    await settle()

    expect(sentTexts()).toEqual(['what is the time'])
  })
})

describe('speech that comes while a check is running', () => {
  it('sends a finished sentence at once, and drops what is said after it without the wake word', async () => {
    await listening()
    const answer = holdCheck('turn on the lights')
    await say(1, 'hey autobot turn on the lights')
    await say(2, 'somebody else talking')

    await answer()
    await vi.advanceTimersByTimeAsync(TURN_HOLD_MS)

    expect(sentTexts()).toEqual(['turn on the lights'])
  })

  it('joins what follows to a sentence that ends unfinished', async () => {
    await listening()
    const answer = holdCheck('turn on the lights and')
    await say(1, 'hey autobot turn on the lights and')
    await say(2, 'close the door')

    await answer()

    expect(sentTexts()).toEqual(['turn on the lights and close the door'])
  })

  it('cuts the wake word off a second part that begins with it', async () => {
    await listening()

    await say(1, 'hey autobot turn on the lights and')
    await say(2, 'Hey AutoBot, close the door')

    expect(sentTexts()).toEqual(['turn on the lights and close the door'])
  })

  it('joins the rest of an utterance the server cut', async () => {
    await listening()
    const answer = holdCheck('this is a very long')
    begin(1)
    ws().say({ type: 'speech_end', utterance: 1, cut: true })
    final(1, 'hey autobot this is a very long')
    await settle()
    await say(2, 'message')

    await answer()

    expect(sentTexts()).toEqual(['this is a very long message'])
    expect(checks()).toHaveLength(2) // the rest is looked at only for a wake word it begins with
  })

  it('admits only the first utterance of the time after a reply', async () => {
    m.language!.value = 'de' // no end words: nothing joins the two
    await listening()
    await say(1, 'hey autobot hallo')
    await replyEnds()

    begin(2)
    stop(2)
    begin(3)
    stop(3)
    final(2, 'und morgen')
    final(3, 'jemand anderes')
    await settle()

    expect(sentTexts()).toEqual(['hallo', 'und morgen'])
  })
})

describe('the rest of a held message', () => {
  it('keeps the words before a phrase the server found further in', async () => {
    await listening()
    await say(1, 'hey autobot turn on the lights and')
    const further = { detected: true, confidence: 1, enabled: true, addressed: true, first_sentence: false }
    m.call.mockImplementationOnce(() => Promise.resolve({ ...further, command: '\u5173\u95e8' }))

    await say(2, '\u6253\u5f00\u706f\u3002AutoBot \u5173\u95e8')

    expect(sentTexts()).toEqual(['turn on the lights and \u6253\u5f00\u706f\u3002AutoBot \u5173\u95e8'])
  })

  it('is sent with it when the person ends the turn while it is being checked', async () => {
    const voice = await listening()
    await say(1, 'hey autobot turn on the lights and')
    const answer = holdCheck('')
    await say(2, 'close the door')

    voice.stopListening()
    await answer()

    expect(sentTexts()).toEqual(['turn on the lights and close the door'])
  })
})

describe('around a reply', () => {
  it('takes an answer without the wake word for a limited time after it', async () => {
    await listening()
    await say(1, 'hey autobot hello')
    await replyEnds()

    await say(2, 'and tomorrow')

    expect(sentTexts()).toEqual(['hello', 'and tomorrow'])
  })

  it('needs the wake word again once that time is over', async () => {
    await listening()
    await say(1, 'hey autobot hello')
    await replyEnds()
    await vi.advanceTimersByTimeAsync(WAKE_FOLLOWUP_MS)

    await say(2, 'and tomorrow')

    expect(sentTexts()).toEqual(['hello'])
  })

  it('can be interrupted by a tap, and needs no wake word right after', async () => {
    const voice = await listening()
    await say(1, 'hey autobot hello')
    chatMessages.push({ id: 'a1', sender: 'assistant', content: 'A first sentence of the reply is here. ', timestamp: new Date() })
    await vi.waitFor(() => expect(voice.state.value).toBe('speaking'))
    await vi.advanceTimersByTimeAsync(WAKE_FOLLOWUP_MS)

    voice.toggleListening()
    await say(2, 'stop that and listen')

    expect(sentTexts()).toEqual(['hello', 'stop that and listen'])
  })
})

describe('when it cannot be used', () => {
  it('sends nothing when the check fails, says so, and goes on listening', async () => {
    const voice = await listening()
    m.call.mockImplementationOnce(() => Promise.reject(new Error('HTTP 503')))

    await say(1, 'hey autobot my private words')

    expect(voice.errorMessage.value).toBe(session('wakeCheckFailed'))
    nowhere(voice, 'private')
    expect(voice.state.value).toBe('listening')
    await say(2, 'hey autobot hello')
    expect(sentTexts()).toEqual(['hello'])
    expect(voice.errorMessage.value).toBe('')
  })

  it('says no wake word is set up while it is switched off for the installation', async () => {
    m.installed = []
    const voice = await listening()
    await settle()

    await say(1, 'hey autobot my private words')

    expect(wakeView.value).toEqual({ kind: 'notSetUp' })
    expect(checks()).toEqual([])
    nowhere(voice, 'private')
  })

  it('learns from a check that it was switched off meanwhile', async () => {
    await listening()
    await settle()
    m.installed = []

    await say(1, 'hey autobot hello')

    expect(wakeView.value).toEqual({ kind: 'notSetUp' })
    expect(sentTexts()).toEqual([])
  })
})

describe('a change while a check is running', () => {
  async function pending(): Promise<{ voice: ReturnType<typeof useVoiceConversation>; answer: () => Promise<void> }> {
    const voice = await listening()
    const answer = holdCheck('hello')
    await say(1, 'hey autobot hello')
    return { voice, answer }
  }

  it('sends nothing after the mode was changed', async () => {
    const { voice, answer } = await pending()
    voice.setMode('walkie-talkie')

    await answer()

    expect(sentTexts()).toEqual([])
    expect(voice.state.value).toBe('idle')
  })

  it('sends nothing after the switch was turned off, and then sends what is said', async () => {
    const { voice, answer } = await pending()
    setWakeWordOnly(false)

    await answer()
    expect(sentTexts()).toEqual([])
    expect(voice.state.value).toBe('listening')
    await say(2, 'what is the time')

    expect(sentTexts()).toEqual(['what is the time'])
  })

  it('sends nothing after the conversation was closed', async () => {
    const { voice, answer } = await pending()
    voice.deactivate()

    await answer()

    expect(sentTexts()).toEqual([])
  })
})
