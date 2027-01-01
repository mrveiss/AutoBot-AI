// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

export interface SentMessage {
  answered: (accepted: boolean) => void
  replaced: () => Promise<boolean>
  /** Run `notify` once the server accepts a later message of this chat (#22987). */
  onReplaced: (notify: () => void) => void
}

/** Chats with a response stream in flight (#21357): a count per chat, so typing state follows the chat. */
export class ActiveStreams {
  private counts = new Map<string, number>()
  private unnamed = 0
  private messages = new Map<string, Promise<boolean>[]>()
  private waiting = new Map<string, { place: number; notify: () => void }[]>()

  /**
   * `begin` for a new message. The server replaces the sender's earlier turn by itself, once it accepts the next
   * message (#16805). The caller reports through `answered` whether the server accepted this one (the first report
   * counts); `replaced` waits for every later message of the chat and is true when one of them was accepted.
   */
  beginMessage(sessionId: string): SentMessage {
    this.begin(sessionId)
    const sent = this.messages.get(sessionId) ?? []
    this.messages.set(sessionId, sent)
    let settle!: (accepted: boolean) => void
    const place = sent.push(new Promise<boolean>((resolve) => (settle = resolve)))
    const answered = (accepted: boolean): void => {
      if (accepted) this.notifyEarlier(sessionId, place)
      settle(accepted)
    }
    const replaced = async (): Promise<boolean> => {
      for (let later = place; later < sent.length; later++) if (await sent[later]) return true
      return false
    }
    const onReplaced = (notify: () => void): void => {
      this.waiting.set(sessionId, [...(this.waiting.get(sessionId) ?? []), { place, notify }])
    }
    return { answered, replaced, onReplaced }
  }

  private notifyEarlier(sessionId: string, place: number): void {
    const waiting = this.waiting.get(sessionId) ?? []
    this.waiting.set(sessionId, waiting.filter((w) => w.place >= place))
    waiting.filter((w) => w.place < place).forEach((w) => w.notify())
  }

  begin(sessionId: string | undefined): void {
    if (sessionId) this.counts.set(sessionId, (this.counts.get(sessionId) ?? 0) + 1)
  }

  end(sessionId: string | undefined): void {
    if (!sessionId) return
    const left = (this.counts.get(sessionId) ?? 1) - 1
    if (left > 0) this.counts.set(sessionId, left)
    else this.counts.delete(sessionId)
  }

  has(sessionId: string): boolean {
    return this.counts.has(sessionId)
  }

  /** Run `work`, which makes the chat a first message waits for: the chat has no id to count yet (#24051). */
  async making<T>(work: () => Promise<T>): Promise<T> {
    this.unnamed++
    try {
      return await work()
    } finally {
      this.unnamed-- // its own only: another send may be making a chat too
    }
  }

  get isMaking(): boolean {
    return this.unnamed > 0
  }

  /** Streams in flight across every chat. */
  get total(): number {
    let n = 0
    for (const c of this.counts.values()) n += c
    return n
  }
}
