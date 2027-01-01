// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #23066: speech refused because no provider is chosen is told apart from speech that is down. */

import { describe, it, expect, vi, beforeEach } from 'vitest'

const notConfigured = vi.fn()
const unavailable = vi.fn()

vi.mock('@/composables/voiceOutputNotices', () => ({
  notifySpeechNotConfigured: () => notConfigured(),
  notifySpeechUnavailable: () => unavailable(),
  notifyLanguageNotSpoken: vi.fn(() => undefined),
  notifyVoiceNotOffered: vi.fn(() => undefined),
}))

import { SPEECH_NOT_CONFIGURED_CODE, saysNotConfigured } from '@/composables/voiceSpeechSetup'
import {
  forgetSentences,
  handleSentenceError,
  isSentenceRefusal,
  sentenceSent,
  sentencesAwaited,
} from '@/composables/voiceSocketSentences'

describe('speech output that is not configured', () => {
  beforeEach(() => {
    notConfigured.mockReset()
    unavailable.mockReset()
    forgetSentences()
  })

  it('says so for a refused sentence, and neither says it again nor waits for it', () => {
    const sayAgain = vi.fn()
    sentenceSent('s1', { text: 'Hello.', voiceId: '', language: 'en' })

    handleSentenceError({ code: SPEECH_NOT_CONFIGURED_CODE, sentence_id: 's1' }, sayAgain)

    expect(notConfigured).toHaveBeenCalledTimes(1)
    expect(unavailable).not.toHaveBeenCalled()
    expect(sayAgain).not.toHaveBeenCalled()
    expect(sentencesAwaited()).toBe(false)
    expect(isSentenceRefusal(SPEECH_NOT_CONFIGURED_CODE)).toBe(true)
  })

  it('reads the code from a refusal, and only from one', async () => {
    const refusal = { text: async () => `{"detail":{"code":"${SPEECH_NOT_CONFIGURED_CODE}"}}` }

    expect(await saysNotConfigured(refusal as Response)).toBe(true)
    expect(await saysNotConfigured({ text: async () => 'down' } as Response)).toBe(false)
    expect(await saysNotConfigured({} as Response)).toBe(false)
  })
})
