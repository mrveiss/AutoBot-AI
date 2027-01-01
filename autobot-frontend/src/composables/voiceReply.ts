// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// One voice turn's reply, spoken sentence by sentence while it streams (#22987), and what speaking over it does
// (#16805). Only the messages this send added are read, and none once a later message has replaced it. The reply
// is over when it has ended, every sentence was handed on, and no speech is owed or playing.

import { watch } from 'vue'
import type { ChatMessage } from '@/stores/useChatStore'
import type { VoiceBubble } from '@/composables/useVoiceConversation'
import { speechSettled } from '@/composables/voiceReplyEnd'
import { SPEAKABLE_TYPES, plainText, speechBudget, speechPlaceholders } from '@/composables/voiceReplyText'
import type { SentMessage } from '@/models/controllers/activeStreams'
import { cancelOwnTurn } from '@/utils/cancelOwnTurn'
import { createLogger } from '@/utils/debugUtils'
import { createSpeechShaper, createTtsStream } from '@/utils/ttsSentences'

const logger = createLogger('voiceReply')

export interface ReplyHooks {
  messagesOf: (chatId: string) => ChatMessage[]
  /** The transcript of the conversation; each reply message gets one bubble. */
  bubbles: { value: VoiceBubble[] }
  say: (sentence: string) => Promise<unknown> | void
  /** No more sentences will follow. */
  flush: () => Promise<unknown> | void
  /** True while speech is owed or playing. */
  busy: () => boolean
  /** The reply has ended and all of it was spoken. */
  ended: () => void
  /** The server accepted a later message of the chat: this reply is to be silenced. */
  replaced: (chatId: string) => void
}

function showReply(bubbles: ReplyHooks['bubbles'], message: ChatMessage): void {
  const id = `vb_reply_${message.id}`
  const bubble = bubbles.value.find((b) => b.id === id)
  if (bubble) bubble.content = message.content
  else bubbles.value.push({ id, sender: 'assistant', content: message.content, timestamp: Date.now() })
}

/** The start of the first word of `text` that differs from `seen`. */
function unchangedTo(seen: string, text: string): number {
  let at = 0
  while (at < seen.length && seen[at] === text[at]) at++
  return at ? text.lastIndexOf(' ', at - 1) + 1 : 0
}

/** Hands each chunk of a growing message to `say` once, shaped for speech. */
function sentenceReader(say: (sentence: string) => void) {
  const read = new Map<string, { chunks: ReturnType<typeof createTtsStream>; shaper: ReturnType<typeof createSpeechShaper>; at: number; seen: string; ended: boolean }>()
  const speak = (sentence: string): void => {
    if (sentence.trim()) say(sentence.trim())
  }
  return (message: ChatMessage, ended: boolean): void => {
    const state = read.get(message.id) ?? { chunks: createTtsStream(), shaper: createSpeechShaper(speechPlaceholders()), at: 0, seen: '', ended: false }
    read.set(message.id, state)
    if (state.ended) return
    const text = plainText(message.content)
    // A tag half written, or an error in the reply's place, changes what was already read: go on from what is unchanged.
    if (!text.startsWith(state.seen)) state.at = unchangedTo(state.seen, text)
    const { spans, consumed } = state.chunks.next(text.slice(state.at))
    for (const span of spans) speak(state.shaper.push(span))
    state.at += consumed
    state.seen = text.slice(0, state.at)
    if (!ended) return
    speak(state.shaper.push(text.slice(state.at)))
    speak(state.shaper.flush())
    state.ended = true
  }
}

export class ReplyFollower {
  private chat: string | null = null
  private before = new Set<string>()
  private since = 0
  private stopped = false
  private done = false
  private said = false
  private unsent = 0
  private chain: Promise<unknown> = Promise.resolve()
  private unwatchMessages: () => void = () => undefined
  private readonly unwatchSettled: () => void
  private readonly fit = speechBudget()
  private readonly read = sentenceReader((sentence) => this.handOn(() => this.speak(sentence)))

  constructor(private readonly hooks: ReplyHooks) {
    // From the start: a send can fail before it has a chat, while earlier audio still plays.
    this.unwatchSettled = watch(speechSettled, () => this.check())
  }

  /** The send has its chat: what the chat holds now is no part of the reply. */
  readonly sent = (chatId: string, message: SentMessage): void => {
    if (this.stopped) return
    this.chat = chatId
    this.before = new Set(this.hooks.messagesOf(chatId).map((m) => m.id))
    this.since = Date.now()
    message.onReplaced(() => this.replaced(chatId))
    this.unwatchMessages = watch(() => this.replies().map((m) => `${m.id}:${m.content}`).join(), () => this.feed(false))
  }

  /** The reply has ended: speak what is left. */
  finish(): void {
    this.done = true // also when stopped: a turn that has ended is never cancelled
    if (this.stopped) return
    this.feed(true)
    this.unwatchMessages() // what the chat gets from now on is not this turn's: history, another person's answer
    this.handOn(() => (this.said ? this.hooks.flush() : undefined)) // never ahead of the last sentence
  }

  /** Speak nothing further from this reply. */
  stop(): void {
    this.stopped = true
    this.unwatchMessages()
    this.unwatchSettled()
  }

  /**
   * The person interrupted: stop, and cancel their turn if the reply is still being written in `cancelIn`, the chat
   * they have open (#16805). Pass null when a message about to be sent replaces the turn by itself.
   */
  interrupt(cancelIn: string | null): void {
    this.stop()
    if (!this.done && this.chat && this.chat === cancelIn) void cancelOwnTurn(this.chat)
  }

  private replaced(chatId: string): void {
    if (this.stopped) return
    this.stop()
    this.hooks.replaced(chatId)
  }

  private replies(): ChatMessage[] {
    if (!this.chat) return []
    return this.hooks.messagesOf(this.chat).filter(
      (m) => m.sender === 'assistant' && m.content && (!m.type || SPEAKABLE_TYPES.has(m.type))
        && !this.before.has(m.id) && new Date(m.timestamp).getTime() >= this.since,
    )
  }

  /** Read every reply message of the turn; all but the last are complete, and the last one when `over`. */
  private feed(over: boolean): void {
    const all = this.replies()
    all.forEach((message, i) => {
      showReply(this.hooks.bubbles, message)
      this.read(message, over || i < all.length - 1)
    })
  }

  private async speak(sentence: string): Promise<void> {
    const text = await this.fit(sentence)
    if (!text || this.stopped) return
    this.said = true
    await this.hooks.say(text)
  }

  /** One after another, so that order is kept. */
  private handOn(send: () => Promise<unknown> | void): void {
    this.unsent++
    this.chain = this.chain
      .then(() => (this.stopped ? undefined : send()))
      .catch((err) => logger.warn('Speaking a sentence failed:', err))
      .finally(() => {
        this.unsent--
        this.check()
      })
  }

  private check(): void {
    if (this.stopped || !this.done || this.unsent > 0 || this.hooks.busy()) return
    this.stop()
    this.hooks.ended()
  }
}

/**
 * The one reply being spoken. Sound over it only ducks the audio (`sound`): nothing is dropped until words come of
 * it (`interrupt`), and a cough leaves the reply as it was (`noise`). A tap interrupts at once.
 */
export function createReplySlot(out: { duck: (on: boolean) => void; silence: () => void }) {
  let current: ReplyFollower | null = null
  let overheard = false
  const hear = (on: boolean): void => {
    overheard = on
    out.duck(on)
  }
  const drop = (): void => {
    current?.stop()
    current = null
    hear(false)
  }
  return {
    /** A reply is being followed. */
    get following(): boolean {
      return current !== null
    },
    /** Someone is making a sound over the reply, not yet known to be words. */
    get overheard(): boolean {
      return overheard
    },
    take(next: ReplyFollower): void {
      drop()
      current = next
    },
    /** The reply is over; a sound that began over it is still waited for. */
    release(reply: ReplyFollower): void {
      if (current !== reply) return
      current = null
      out.duck(false)
    },
    drop,
    sound: (): void => hear(true),
    noise(): void {
      if (overheard) hear(false)
    },
    interrupt(cancelIn: string | null): void {
      out.silence()
      current?.interrupt(cancelIn)
      drop()
    },
  }
}
