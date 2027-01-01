// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Keeps a half-finished sentence back until the rest of it arrives (#13105). The hold starts after the silence
// tolerance has already passed. The words are sent as they are `holdMs` after the last of them, and never later
// than `maxMs` after they were first held, however long the person seems to be talking. While they talk, or words
// of theirs are still being transcribed or awaited from the server, the shorter wait does not run. Held words that are not sent are handed to
// `dropped`, never silently forgotten.

import { ref } from 'vue'
import { getEnvPositiveInt } from '@autobot/ui'
import { endsUnfinished, hasEndWords } from '@/utils/turnEnd'

export const TURN_HOLD_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_TURN_HOLD_MS', 4000)
export const TURN_HOLD_MAX_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_TURN_HOLD_MAX_MS', 15000)
// A piece the server cut waits for the rest of it, which may itself be as long as the server lets one be (#22986).
export const TURN_CUT_MAX_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_TURN_CUT_MAX_MS', 120000)

export interface TurnHoldHooks {
  send: (text: string) => void
  /** Held words that will not be sent: the person is to be told. */
  dropped: (text: string) => void
  /** Changes when the chat is switched or gets a message meanwhile: what was held is then out of date. */
  mark: () => string
}

export function createTurnHold(hooks: TurnHoldHooks, holdMs: number = TURN_HOLD_MS, maxMs: number = TURN_HOLD_MAX_MS) {
  const pending = ref('') // a ref: what follows from `holding` is shown (#20976)
  let heldAt = ''
  let due = 0
  let latest = 0
  let talking = false
  let transcribing = false
  let expected = false // words of theirs are still to come from the server (#22986)
  let cutShort = false // the words about to be taken are only the first part of what was said
  const deferred: Blob[] = [] // speech that ended while earlier speech was being transcribed
  let timer: ReturnType<typeof setTimeout> | undefined

  const clear = (): void => {
    clearTimeout(timer)
    pending.value = ''
  }
  /** Hand the held words to `to`, and hold nothing. */
  const release = (to: (text: string) => void): void => {
    const text = pending.value
    clear()
    if (text) to(text)
  }
  /** Forget words whose chat has moved on, and say so. */
  const expire = (): void => {
    if (pending.value && heldAt !== hooks.mark()) release(hooks.dropped)
  }
  const send = (): void => {
    expire()
    release(hooks.send)
  }
  const arm = (): void => {
    if (!pending.value) return
    clearTimeout(timer)
    const until = talking || transcribing || expected || deferred.length > 0 ? latest : due
    timer = setTimeout(send, Math.max(0, until - Date.now()))
  }
  const now = (nowTalking: boolean, nowTranscribing: boolean): void => {
    talking = nowTalking
    transcribing = nowTranscribing
    arm()
  }
  const reset = (): void => {
    deferred.length = 0
    talking = false
    transcribing = false
    expected = false
    cutShort = false
  }

  return {
    /**
     * The words to send now, or '' while the turn waits for the rest. With *alone* (#20976) only an unfinished or
     * cut message waits: a finished one is not held for other speech, which has to be addressed for itself.
     */
    take(text: string, language: string, alone = false): string {
      expire()
      const kept = pending.value
      const whole = kept ? `${kept} ${text}` : text
      const unfinished = endsUnfinished(whole, language)
      const cut = cutShort
      cutShort = false
      const more = cut || (!alone && (talking || expected || deferred.length > 0) && hasEndWords(language))
      transcribing = false
      clear()
      if (!unfinished && !more) return whole
      if (!kept) heldAt = hooks.mark()
      if (!kept || cut) latest = Date.now() + (cut ? TURN_CUT_MAX_MS : maxMs)
      due = unfinished ? Math.min(Date.now() + holdMs, latest) : Date.now()
      pending.value = whole
      arm()
      return ''
    },
    /** The person is talking. */
    speaking: (): void => now(true, transcribing),
    /** They stopped, and nothing of it will be transcribed. */
    quiet: (): void => now(false, transcribing),
    /** Their speech is being transcribed. */
    transcribing: (): void => now(false, true),
    /** The transcription brought no words. */
    nothing: (): void => {
      cutShort = false
      now(talking, false)
    },
    /** The words taken next were cut off: they wait for the rest, whatever the language. */
    goesOn(): void {
      cutShort = true
    },
    /** Add words to what is held, if anything is. */
    append(text: string): void {
      if (pending.value) pending.value = `${pending.value} ${text}`
    },
    /** Whether words of speech that has already ended are still to come. */
    expecting(more: boolean): void {
      expected = more
      arm()
    },
    /** Speech to transcribe after the one in hand, when it is to be kept. */
    defer(audio: Blob, keep: boolean): void {
      if (keep) deferred.push(audio)
      now(false, transcribing)
    },
    next: (): Blob | undefined => deferred.shift(),
    /** Words are kept back for the rest of the sentence, and their chat has not moved on. */
    get holding(): boolean {
      return pending.value !== '' && heldAt === hooks.mark()
    },
    /** Speech is waiting to be transcribed. */
    get waiting(): boolean {
      return deferred.length > 0
    },
    /** Send what is held now, because the person ended the turn. */
    flush(): void {
      send()
      reset()
    },
    /** Give the turn up: the conversation was closed or changed. */
    drop(): void {
      release(hooks.dropped)
      reset()
    },
  }
}
