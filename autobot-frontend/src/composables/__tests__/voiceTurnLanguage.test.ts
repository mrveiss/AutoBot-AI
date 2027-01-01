// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #20113: the language the page names for the browser's recogniser, what it carries to the next turn, and when it
// says that the language was not clear.

import { describe, it, expect, vi, beforeEach } from 'vitest'

const chat = vi.hoisted(() => ({
  currentSessionId: 'c1',
  sessions: [{ id: 'c1', messages: [] as { id?: string; sender: string; metadata?: Record<string, unknown> }[] }],
}))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => chat }))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: { value: 'en' } }) }))

import {
  heardTurn,
  inTurnLanguage,
  listenIn,
  preferredLanguageChanged,
  previousLanguage,
  rememberTurn,
  resetTurnLanguage,
  turnOptions,
} from '../voiceTurnLanguage'
import { languageNotice, turnMetadata } from '@/utils/turnLanguage'

describe('voiceTurnLanguage', () => {
  beforeEach(() => {
    resetTurnLanguage()
    chat.sessions[0].messages = []
  })

  it('names the preference for the browser recogniser in a new chat, and says it cannot detect', () => {
    expect(listenIn('lv')).toBe('lv')
    expect(turnOptions()).toEqual({ turn_language: 'lv', turn_language_source: 'named' })
    expect(languageNotice.value).toEqual({ messageKey: 'chat.voice.browserLanguage', code: 'lv' })
  })

  it("takes the chat's last voice turn over the preference, also after a reload", () => {
    chat.sessions[0].messages = [{ sender: 'user', metadata: { turn_language: 'lv' } }, { sender: 'assistant' }]

    expect(previousLanguage()).toBe('lv')
    expect(listenIn('en')).toBe('lv')
  })

  it.each([
    [{ turn_language: 'lv' }, ['Labdien.', 'lv']],
    [undefined, ['Labdien.']],
  ])('auto-speaks a reply in the language of the voice turn it answers, else as before: %o', (metadata, asked) => {
    chat.sessions[0].messages = [{ id: 'u1', sender: 'user', metadata }, { id: 'a1', sender: 'assistant' }]
    const say = vi.fn()

    inTurnLanguage(say, 'a1')('Labdien.')

    expect(say.mock.calls).toEqual([asked])
  })

  it("puts a voice turn's language on the page's own message, and nothing on a typed one", () => {
    expect(turnMetadata({ turn_language: 'lv', turn_language_source: 'spoken', language: 'en' })).toEqual({
      metadata: { turn_language: 'lv', turn_language_source: 'spoken' },
    })
    expect(turnMetadata({ language: 'lv' })).toEqual({})
  })

  it('takes a preference changed during the conversation', () => {
    rememberTurn('c1', 'lv')
    preferredLanguageChanged('en')

    expect(listenIn('en')).toBe('en')
  })

  it.each([
    [{ code: 'lv', source: 'carried' as const, heard: 'en' }, true],
    [{ code: 'lv', source: 'carried' as const, heard: 'lv' }, false],
    [{ code: 'lv', source: 'spoken' as const, heard: 'lv' }, false],
  ])('says the language was not clear only when it matters: %o', (turn, said) => {
    rememberTurn('c1', 'lv')
    heardTurn(turn)

    expect(languageNotice.value !== null).toBe(said)
  })

  it('says it on a first turn that was not decided by the audio', () => {
    heardTurn({ code: 'en', source: 'preference', heard: '' })

    expect(languageNotice.value).toEqual({ messageKey: 'chat.voice.languageUnclear', code: 'en' })
  })
})
