// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The one SSE line reader (#23260). A frame can be split across reads, so bytes are decoded with
 * `{ stream: true }` and the unfinished last line is kept until its newline arrives.
 */

/** Return `false` from the handler to stop reading (e.g. on `[DONE]`). */
export type SseLineHandler = (line: string) => void | boolean | Promise<void | boolean>

/** Split `buffer + text` into complete lines and the unfinished remainder. */
export function splitSseLines(buffer: string, text: string): { lines: string[]; rest: string } {
  const parts = (buffer + text).split('\n')
  return { lines: parts.slice(0, -1), rest: parts[parts.length - 1] }
}

/** The payload of a `data:` line (one optional space after the colon), or null for any other line. */
export function sseData(line: string): string | null {
  if (!line.startsWith('data:')) return null
  const payload = line.slice(5)
  return (payload.startsWith(' ') ? payload.slice(1) : payload).replace(/\r$/, '')
}

async function drain(lines: string[], onLine: SseLineHandler): Promise<boolean> {
  for (const line of lines) {
    if (!line.trim()) continue
    if ((await onLine(line.replace(/\r$/, ''))) === false) return false
  }
  return true
}

/**
 * Read an event-stream body, handing each JSON `data:` frame to `onFrame`. The `[DONE]` marker is skipped; a
 * frame that is not JSON goes to `onBadFrame` and reading goes on.
 */
export async function readSseJson<T>(
  body: ReadableStream<Uint8Array>,
  onFrame: ((frame: T) => void) | undefined,
  onBadFrame: (error: unknown) => void
): Promise<void> {
  await readSseLines(body.getReader(), (line) => {
    const data = sseData(line)
    if (data === null || data === '[DONE]') return
    let frame: T
    try {
      frame = JSON.parse(data) as T
    } catch (error: unknown) {
      onBadFrame(error)
      return
    }
    onFrame?.(frame)
  })
}

/**
 * Read `reader` to its end, calling `onLine` for each complete non-blank line. The trailing line without a
 * newline is delivered when the stream ends. When the handler returns `false` the stream is cancelled, so the
 * connection is not leaked; the caller still owns the lock (`releaseLock()` after a cancel is safe).
 *
 * A multi-line `data:` field is delivered one line at a time, not joined with `\n`; no AutoBot server emits one.
 */
export async function readSseLines(
  reader: ReadableStreamDefaultReader<Uint8Array>,
  onLine: SseLineHandler
): Promise<void> {
  const decoder = new TextDecoder()
  let rest = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    const split = splitSseLines(rest, decoder.decode(value, { stream: true }))
    rest = split.rest
    let goOn = false
    try {
      goOn = await drain(split.lines, onLine)
    } finally {
      // A stopped read, or a handler that throws, must not leave the connection open. cancel() rejects only when
      // the stream has already errored; that error reaches the caller like any read error. This module stays
      // dependency-free because the embed widget bundles it (src/embed/AutobotWidget.ts).
      if (!goOn) await reader.cancel()
    }
    if (!goOn) return
  }
  await drain([rest + decoder.decode()], onLine)
}
