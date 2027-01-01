// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The wake word of hands-free mode (#20976): which of what was heard is the person's message. The server matches the
// phrase and cuts it off (`/api/wake_word/check`); this keeps the state around it.
//
//   waiting   only an utterance a sentence of which begins with the wake word passes; the rest is dropped, and
//             its text goes nowhere
//   open      one message needs no wake word: after the wake word alone, after a reply, or after a tap that
//             interrupted one. It is the first that BEGAN in that time, however long it lasts.
//
// Words the turn hold keeps are the first part of an admitted message, unfinished or cut: what follows needs no wake
// word, and a wake word in its first sentence is still cut off.

import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import { getEnvPositiveInt } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { conversationMode } from '@/composables/browserSpeech'
import { wakeWordOnly } from '@/composables/voiceWakePreference'
import type { ConversationState } from '@/composables/useVoiceConversation'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('voiceWakeGate')

/** How long the message may follow the wake word said alone, or a tap that interrupted a reply. */
export const WAKE_COMMAND_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_WAKE_COMMAND_MS', 10000)
/** How long after a reply the person may answer without the wake word. */
export const WAKE_FOLLOWUP_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_WAKE_FOLLOWUP_MS', 8000)

export type WakeView =
  | { kind: 'open' }
  | { kind: 'notSetUp' }
  | { kind: 'waiting'; words: string[]; ignored: boolean }

const open = ref(false)
const ignored = ref(false) // something was heard and dropped; never what
const words = ref<string[] | null>(null) // null: not read; empty: no wake word is set up
const running = shallowRef<() => boolean>(() => false) // the conversation listens or answers
const held = shallowRef<() => boolean>(() => false) // the turn hold keeps words of a message

const applies = (): boolean => wakeWordOnly.value && conversationMode.value === 'hands-free'

/** What the conversation view shows of the wake word; null where it plays no part. */
export const wakeView = computed<WakeView | null>(() => {
  if (!applies() || !running.value()) return null
  if (words.value?.length === 0) return { kind: 'notSetUp' }
  if (open.value || held.value()) return { kind: 'open' }
  return { kind: 'waiting', words: words.value ?? [], ignored: ignored.value }
})

export interface WakeGateHooks {
  state: Ref<ConversationState>
  isActive: Ref<boolean>
  errorMessage: Ref<string>
  /** The turn hold keeps words of an admitted message. */
  holding: () => boolean
  say: (key: string) => string
}

export function createWakeGate(hooks: WakeGateHooks) {
  let epoch = 0 // moved on by a teardown or the switch: a check in flight then changes nothing
  let checking = 0
  let chain: Promise<unknown> = Promise.resolve() // one check at a time, in the order the words were said
  let timer: ReturnType<typeof setTimeout> | undefined
  let grant: { since: number; until: number } | null = null // one message that begins in it needs no wake word
  running.value = () => hooks.isActive.value && hooks.state.value !== 'idle'
  held.value = () => hooks.holding()

  function close(): void {
    clearTimeout(timer)
    grant = null
    open.value = false
  }

  function openFor(ms: number, since: number = Date.now()): void {
    if (!applies()) return
    close()
    grant = { since, until: Date.now() + ms }
    open.value = true
    timer = setTimeout(() => {
      open.value = false // the grant stays: speech that began in time may end after it
    }, ms)
  }

  /** Whether speech that began at *at* needs no wake word. */
  const admitted = (at: number): boolean => grant !== null && at >= grant.since && at < grant.until

  function reset(): void {
    epoch++
    checking = 0
    chain = Promise.resolve()
    ignored.value = false
    close()
  }

  /** Read the words to say, or that there are none. */
  async function refresh(): Promise<void> {
    if (!applies()) return
    try {
      const status = await apiClient.call('get', '/api/voice/speech-setup/status', { query: { wake_words: true } })
      words.value = status.wake_words ?? null
    } catch (error) {
      logger.warn('Could not read the wake words', error)
      words.value = null
    }
  }

  /** The server's answer, or null when there is none a message could be taken from. Nothing of *text* is logged. */
  async function ask(
    text: string,
  ): Promise<{ addressed: boolean; command: string; first: boolean; enabled: boolean } | null> {
    try {
      const answer = await apiClient.call('post', '/api/wake_word/check', { body: { text, confidence: 1 } })
      const addressed = answer.detected && answer.addressed === true
      const whole = typeof answer.enabled === 'boolean' && typeof answer.addressed === 'boolean'
      if (!whole || (addressed && typeof answer.command !== 'string')) return null
      const first = answer.first_sentence === true
      return { addressed, command: answer.command ?? '', first, enabled: answer.enabled === true }
    } catch (error) {
      logger.warn('The wake word check failed', error instanceof Error ? error.name : 'unknown error')
      return null
    }
  }

  function report(failed: boolean): void {
    const message = hooks.say('wakeCheckFailed')
    if (failed) hooks.errorMessage.value = message
    else if (hooks.errorMessage.value === message) hooks.errorMessage.value = ''
  }

  /** The rest of an admitted message: taken as it is, less a wake word in its first sentence. */
  async function rest(text: string, asked: number): Promise<string | null> {
    const answer = await ask(text)
    if (asked !== epoch) return null
    // A phrase further in is part of the message: cutting there would lose the words before it.
    return answer?.addressed && answer.first ? answer.command : text
  }

  async function decide(text: string, startedAt: number, asked: number): Promise<string | null> {
    if (hooks.holding()) return rest(text, asked)
    if (words.value?.length === 0) await refresh() // it may have been set up since
    if (asked !== epoch || words.value?.length === 0) return null
    const answer = await ask(text)
    if (asked !== epoch) return null
    report(!answer)
    if (!answer) return null
    if (!answer.enabled) {
      words.value = []
      return null
    }
    if (answer.addressed) {
      ignored.value = false
      // Alone, the message is still to come: it may have begun while this was being checked.
      if (answer.command) close()
      else openFor(WAKE_COMMAND_MS, startedAt)
      return answer.command
    }
    if (admitted(startedAt)) {
      close() // one message only
      return text
    }
    ignored.value = true
    return null
  }

  watch(wakeWordOnly, () => {
    reset()
    if (hooks.isActive.value) void refresh()
  }, { flush: 'sync' })

  return {
    applies,
    reset,
    refresh,
    close,
    admitted,
    /** Whether what is being said now needs no wake word. */
    isOpen: (): boolean => !applies() || open.value || hooks.holding(),
    /** A check is in flight. */
    pending: (): boolean => checking > 0,
    /** The words of *text* to send; '' for the wake word alone; null when nothing of it is to be used. */
    admit(text: string, startedAt: number): Promise<string | null> {
      const asked = epoch
      checking++
      const verdict = chain
        .then(() => (asked === epoch ? decide(text, startedAt, asked) : null))
        .finally(() => {
          if (asked === epoch) checking--
        })
      chain = verdict.catch(() => null)
      return verdict
    },
    replyEnded: (): void => openFor(WAKE_FOLLOWUP_MS),
    interrupted: (): void => openFor(WAKE_COMMAND_MS),
    /** Waiting for the wake word, for the state's label. */
    get waiting(): boolean {
      return applies() && !open.value && !hooks.holding()
    },
    /** Test-only: forget what was read as well. */
    forget(): void {
      reset()
      words.value = null
    },
  }
}

export type WakeGate = ReturnType<typeof createWakeGate>
