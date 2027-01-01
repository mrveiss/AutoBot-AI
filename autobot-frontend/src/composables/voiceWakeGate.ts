// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The wake word of hands-free mode (#20976): which of what was heard is the person's message. The server matches the
// phrase and cuts it off (`/api/wake_word/check`); this keeps the state around it.
//
//   waiting   only an utterance with the wake word passes; the rest is dropped, and its text goes nowhere
//   open      the next utterance is the message: after the wake word alone, after a reply, or after a tap that
//             interrupted one. It closes after a time, and when a message is sent.
//
// Words the turn hold keeps are the first part of an admitted message: what follows needs no wake word.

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

const applies = (): boolean => wakeWordOnly.value && conversationMode.value === 'hands-free'

/** What the conversation view shows of the wake word; null where it plays no part. */
export const wakeView = computed<WakeView | null>(() => {
  if (!applies() || !running.value()) return null
  if (words.value?.length === 0) return { kind: 'notSetUp' }
  if (open.value) return { kind: 'open' }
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
  running.value = () => hooks.isActive.value && hooks.state.value !== 'idle'

  function close(): void {
    clearTimeout(timer)
    open.value = false
  }

  function openFor(ms: number): void {
    if (!applies()) return
    close()
    open.value = true
    timer = setTimeout(close, ms)
  }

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
      words.value = (await apiClient.call('get', '/api/voice/speech-setup/status')).wake_words ?? null
    } catch (error) {
      logger.warn('Could not read the wake words', error)
      words.value = null
    }
  }

  /** The server's answer, or null when there is none a message could be taken from. Nothing of *text* is logged. */
  async function ask(text: string): Promise<{ detected: boolean; command: string; enabled: boolean } | null> {
    try {
      const answer = await apiClient.call('post', '/api/wake_word/check', { body: { text, confidence: 1 } })
      const cut = !answer.detected || typeof answer.command === 'string'
      if (typeof answer.enabled !== 'boolean' || !cut) return null
      return { detected: answer.detected, command: answer.command ?? '', enabled: answer.enabled }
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

  async function decide(text: string, wasOpen: boolean, asked: number): Promise<string | null> {
    if (hooks.holding()) return text // the rest of a message that was admitted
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
    if (answer.detected) {
      ignored.value = false
      // Alone, the message is still to come. With words, they may be held for the rest; sending them closes it.
      openFor(WAKE_COMMAND_MS)
      return answer.command
    }
    if (wasOpen || open.value) return text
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
    /** Whether what is being said now needs no wake word. */
    isOpen: (): boolean => !applies() || open.value || hooks.holding(),
    /** A check is in flight. */
    pending: (): boolean => checking > 0,
    /** The words of *text* to send; '' for the wake word alone; null when nothing of it is to be used. */
    admit(text: string, wasOpen: boolean): Promise<string | null> {
      const asked = epoch
      checking++
      const verdict = chain
        .then(() => (asked === epoch ? decide(text, wasOpen, asked) : null))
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
      return applies() && !open.value
    },
    /** Test-only: forget what was read as well. */
    forget(): void {
      reset()
      words.value = null
    },
  }
}

export type WakeGate = ReturnType<typeof createWakeGate>
