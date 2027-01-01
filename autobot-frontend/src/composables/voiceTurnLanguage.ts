// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The one language of a voice turn (#20113): the transcript, the reply and its speech use it. With AutoBot's own
// recognition the server decides it from the audio. The browser's recogniser is told a language and hears nothing
// else, so there the page names it: the chat's last one, else the preference.

import { ref } from 'vue'
import { usePreferences } from '@/composables/usePreferences'
import { useChatStore } from '@/stores/useChatStore'
import { baseCode, languageNotice, type TurnLanguage, type TurnLanguageSource } from '@/utils/turnLanguage'

/** The preference's language, as the voice controls show it (#1334). */
export const currentLanguage = ref('en')

const _byChat = new Map<string, string>() // each chat's last voice turn in this page
let _current: TurnLanguage | null = null // of the utterance in hand

export function shortLanguage(): string {
  const { language } = usePreferences()
  currentLanguage.value = language.value || 'en'
  return currentLanguage.value
}

const openChat = (): string => useChatStore().currentSessionId ?? ''

/** The language of the open chat's last voice turn: of this page, else as stored with the message. */
export function previousLanguage(): string {
  const chat = openChat()
  const kept = _byChat.get(chat)
  if (kept) return kept
  const messages = useChatStore().sessions.find((s) => s.id === chat)?.messages ?? []
  for (let i = messages.length - 1; i >= 0; i--) {
    const code = messages[i].sender === 'user' ? baseCode(messages[i].metadata?.turn_language) : ''
    if (code) return code
  }
  return ''
}

/** An utterance that will be sent came with this language. The person is told only when it was not clear. */
export function heardTurn(turn: TurnLanguage | null): void {
  _current = turn
  const decided = !turn || turn.source === 'spoken' || turn.source === 'named'
  const unclear = !decided && ((!!turn.heard && turn.heard !== turn.code) || !previousLanguage())
  languageNotice.value = unclear ? { messageKey: 'chat.voice.languageUnclear', code: turn.code } : null
}

/** The language the browser's recogniser is to listen in. */
export function listenIn(preference: string): string {
  const code = previousLanguage() || baseCode(preference)
  _current = code ? { code, source: 'named' } : null
  languageNotice.value = code ? { messageKey: 'chat.voice.browserLanguage', code } : null
  return code || preference
}

/** What goes with the message of this turn; nothing when no language is known. */
export function turnOptions(): { turn_language?: string; turn_language_source?: TurnLanguageSource } {
  return _current ? { turn_language: _current.code, turn_language_source: _current.source } : {}
}

export const turnCode = (): string => _current?.code ?? ''

/** The language of what is being said, for the words a sentence does not end on. */
export const spokenIn = (preference: string): string => turnCode() || preference

export function rememberTurn(chatId: string, code: string | undefined): void {
  if (code) _byChat.set(chatId, code)
}

/** A preference changed during a conversation is the newest thing the person said about their language. */
export function preferredLanguageChanged(preference: string): void {
  const code = baseCode(preference)
  if (code && previousLanguage()) _byChat.set(openChat(), code)
}

/**
 * *say* for the automatic speaking of the reply *replyId* in the open chat: in the language of the voice turn it
 * answers, so a conversation closed mid-reply is still judged by it. A reply to a typed message is said as before.
 */
export function inTurnLanguage(
  say: (text: string, turnLanguage?: string) => unknown,
  replyId: string,
): (text: string) => void {
  const messages = useChatStore().sessions.find((s) => s.id === openChat())?.messages ?? []
  const before = messages.slice(0, messages.findIndex((m) => m.id === replyId))
  const code = baseCode(before.reverse().find((m) => m.sender === 'user')?.metadata?.turn_language)
  return (text) => void (code ? say(text, code) : say(text))
}

export function resetTurnLanguage(): void {
  _byChat.clear()
  _current = null
  languageNotice.value = null
  currentLanguage.value = 'en'
}
