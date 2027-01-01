// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The utterances the server's live channel reports (#22986), by their numbers: which of them are waited for, what the
// turn hold (#13105) is told of each, and whether one was spoken over a reply or is its echo (#16805, #1371).
// A partial is shown as provisional text and goes nowhere else.

import type { Ref } from 'vue'
import type { ChannelMessage } from '@/composables/voiceAudioSocket'
import { spokenIn } from '@/composables/voiceTurnLanguage'
import type { createTurnHold } from '@/composables/turnHold'
import type { createReplySlot } from '@/composables/voiceReply'
import type { ConversationState } from '@/composables/useVoiceConversation'
import { answeredLanguage, type TurnLanguage } from '@/utils/turnLanguage'
import { hasEndWords } from '@/utils/turnEnd'

export interface UtteranceHooks {
  state: Ref<ConversationState>
  isActive: Ref<boolean>
  errorMessage: Ref<string>
  currentTranscript: Ref<string>
  hold: ReturnType<typeof createTurnHold>
  replies: ReturnType<typeof createReplySlot>
  preferred: () => string
  coolingDown: () => boolean
  say: (key: string) => string
  /** What an utterance was heard to say; '' for no words. */
  heard: (
    text: string, language: TurnLanguage | null, overReply: boolean, heardAt: number, cut: boolean, startedAt: number,
  ) => void
  /** The wake word of hands-free mode (#20976). */
  wake?: { applies: () => boolean; isOpen: () => boolean; pending: () => boolean }
  nothingHeard: () => void
  /** Let a reply that was spoken over go on, unless more of the person's speech is about. */
  goOn: () => void
  awaitNextSpeech: () => void
}

interface Begun {
  overReply: boolean
  /** It began during a reply, with nothing heard over the reply. */
  ignored: boolean
  /** It is the rest of an utterance the server cut at its longest. */
  continues: boolean
  /** When it began, and whether it needed no wake word then (#20976). */
  at: number
  open: boolean
}

interface Awaited {
  overReply: boolean
  heardAt: number
  /** The server cut it at its longest: the next one goes on with it. */
  cut: boolean
  at: number
  open: boolean
}

export function createStreamUtterances(hooks: UtteranceHooks) {
  const { state, replies, hold, currentTranscript } = hooks
  const begun = new Map<number, Begun>() // being spoken
  const awaited = new Map<number, Awaited>() // ended, their words not yet here
  let cut = false // the last one that ended was cut short, so the next one goes on with it

  // The echo cooldown is judged when an utterance ends, as the page's detector did: an answer may begin in it.
  function started(utterance: number): void {
    const ignored = !replies.overheard && state.value !== 'listening' && awaited.size === 0 && !checking()
    const open = hooks.wake?.isOpen() ?? true
    begun.set(utterance, { overReply: replies.overheard, ignored, continues: cut, at: Date.now(), open })
    cut = false
    hold.speaking()
  }

  /** What was said before is still being checked for the wake word, with no reply on its way (#20976). */
  function checking(): boolean {
    return !!hooks.wake?.pending() && !replies.following
  }

  function calledOff(utterance: number): void {
    begun.delete(utterance)
    currentTranscript.value = ''
    hold.quiet()
    hooks.goOn()
  }

  /** Whether the words of an utterance that has just ended are wanted. */
  function wanted(began: Begun | undefined): boolean {
    if (!hooks.isActive.value) return false
    if (replies.overheard) return true // words over a reply decide whether it is interrupted
    if (began?.ignored) return false
    if (began?.overReply || began?.continues) return true
    // Speech that ended while the one before is still awaited counts only as the rest of a sentence (#13105).
    // With a wake word it may be the message that follows it (#20976).
    if (awaited.size > 0) return !!hooks.wake?.applies() || hasEndWords(spokenIn(hooks.preferred()))
    return (state.value === 'listening' || checking()) && !hooks.coolingDown()
  }

  function ended(utterance: number, cutShort: boolean): void {
    const began = begun.get(utterance)
    begun.delete(utterance)
    if (!wanted(began)) {
      currentTranscript.value = ''
      return hold.quiet()
    }
    const overReply = replies.overheard || !!began?.overReply
    cut = cutShort
    const open = began?.open ?? true
    const at = began?.at ?? Date.now()
    awaited.set(utterance, { overReply, heardAt: performance.now(), cut: cutShort, at, open })
    hold.transcribing()
    // Over a reply only words change the state, and so does speech that still needs the wake word (#20976).
    if (!replies.overheard && open) state.value = 'processing'
  }

  /** Take *utterance* off the list, and tell the hold whether more words are still to come. */
  function settle(utterance: number): Awaited | undefined {
    const waiting = awaited.get(utterance)
    if (!waiting) return undefined
    awaited.delete(utterance)
    hold.expecting(awaited.size > 0)
    currentTranscript.value = ''
    return waiting
  }

  function answered(utterance: number, message: ChannelMessage): void {
    const waiting = settle(utterance)
    if (!waiting) return
    const text = (message.text ?? '').trim()
    hooks.heard(text, answeredLanguage(message), waiting.overReply, waiting.heardAt, waiting.cut, waiting.at)
  }

  /** An error of one utterance: it brought no words. */
  function refused(utterance: number, code: string): void {
    if (!settle(utterance)) return
    const key = code === 'voice.recognition_behind' ? 'recognitionBehind' : 'transcriptionFailed'
    hooks.errorMessage.value = hooks.say(key)
    hooks.nothingHeard()
  }

  /** A guess at what is being said: shown, never sent. */
  function guessed(utterance: number, text: string): void {
    const began = begun.get(utterance)
    // A guess at speech that still needs the wake word is not shown (#20976).
    const open = awaited.get(utterance)?.open ?? began?.open ?? true
    if (hooks.wake?.applies() && !open) return
    if (hooks.isActive.value && (awaited.has(utterance) || (began && !began.ignored))) currentTranscript.value = text
  }

  function forget(): void {
    begun.clear()
    awaited.clear()
    cut = false
    hold.expecting(false)
  }

  return {
    take(message: ChannelMessage): void {
      const utterance = message.utterance
      if (utterance === undefined) return
      if (message.type === 'speech_start') started(utterance)
      else if (message.type === 'speech_cancel') calledOff(utterance)
      else if (message.type === 'speech_end') ended(utterance, message.cut === true)
      else if (message.type === 'final') answered(utterance, message)
      else if (message.type === 'partial') guessed(utterance, message.text ?? '')
      else if (message.type === 'error') refused(utterance, message.code ?? '')
    },
    forget,
    /** The connection went, and with it what was being said or recognised; held words stay with the hold. */
    lost(): void {
      const midway = awaited.size > 0 || [...begun.values()].some((began) => !began.ignored)
      forget()
      hold.quiet()
      hold.nothing()
      if (!midway) return
      currentTranscript.value = ''
      hooks.errorMessage.value = hooks.say('utteranceLost')
      hooks.goOn()
      if (state.value === 'processing' && !replies.following) hooks.awaitNextSpeech()
    },
    get speaking(): boolean {
      return begun.size > 0
    },
    /** Something is being said whose words will be wanted. */
    get wantedSpeech(): boolean {
      return [...begun.values()].some((began) => !began.ignored)
    },
    /** The last utterance was cut and the rest of it has not begun. */
    get continuing(): boolean {
      return cut
    },
    get awaiting(): boolean {
      return awaited.size > 0
    },
  }
}
