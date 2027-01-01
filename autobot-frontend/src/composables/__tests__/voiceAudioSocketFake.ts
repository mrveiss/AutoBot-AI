// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** A stand-in for the socket of the live audio channel, for the voice tests (#22986). */

export class FakeAudioSocket {
  static OPEN = 1
  static made: FakeAudioSocket[] = []
  static last = (): FakeAudioSocket => FakeAudioSocket.made[FakeAudioSocket.made.length - 1]
  readyState = 0
  bufferedAmount = 0
  closedWith: number | null = null
  sent: Record<string, unknown>[] = []
  frames: ArrayBuffer[] = []
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onclose: ((event: { code: number; reason: string }) => void) | null = null

  constructor(
    readonly url: string,
    readonly protocols?: string[],
  ) {
    FakeAudioSocket.made.push(this)
  }

  send(data: string | ArrayBuffer): void {
    if (typeof data === 'string') this.sent.push(JSON.parse(data))
    else this.frames.push(data)
  }

  close(code = 1000): void {
    this.closedWith = code
    this.readyState = 3
  }

  /** The server accepts the connection. */
  open(): void {
    this.readyState = 1
    this.onopen?.()
  }

  say(message: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(message) })
  }

  /** The server closes the connection. */
  end(code: number, reason = ''): void {
    this.readyState = 3
    this.onclose?.({ code, reason })
  }
}
