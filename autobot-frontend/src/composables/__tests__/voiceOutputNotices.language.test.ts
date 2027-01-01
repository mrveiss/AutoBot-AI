// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #20113: a voice turn that cannot be spoken is said once for each language, and is neither retried nor said as
// a broken speech service.

import { describe, it, expect, vi } from 'vitest'

const toast = vi.hoisted(() => vi.fn())
vi.mock('@autobot/ui', async (original) => ({
  ...(await original<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast: toast }),
}))
vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({}) }))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: { value: 'en' } }) }))
vi.mock('@/composables/voiceTextLimit', () => ({ textRefused: () => undefined }))

import { handleSentenceError, sentenceSent, sentencesAwaited } from '../voiceSocketSentences'

describe('a voice turn in a language that cannot be spoken', () => {
  it('drops the sentence and says so once', () => {
    const again = vi.fn()
    for (const id of ['s1', 's2']) {
      sentenceSent(id, { text: 'sveiki', voiceId: '', language: 'lv', turnLanguage: 'lv' })
      handleSentenceError({ code: 'voice.language_not_supported', sentence_id: id }, again)
    }

    expect(toast).toHaveBeenCalledTimes(1)
    expect(again).not.toHaveBeenCalled()
    expect(sentencesAwaited()).toBe(false)
  })
})
