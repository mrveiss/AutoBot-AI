// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #23260: the one SSE reader keeps a frame that is split across reads.
import { describe, it, expect } from 'vitest'
import { readSseLines, sseData, splitSseLines } from '../sseReader'

/** A reader that yields each byte chunk as its own read. */
function readerOf(chunks: Uint8Array[]): ReadableStreamDefaultReader<Uint8Array> {
  let i = 0
  return new ReadableStream<Uint8Array>({
    pull(c) { if (i < chunks.length) c.enqueue(chunks[i++]); else c.close() }
  }).getReader()
}
const enc = (s: string) => new TextEncoder().encode(s)

async function collect(chunks: Uint8Array[]): Promise<string[]> {
  const lines: string[] = []
  await readSseLines(readerOf(chunks), (l) => { lines.push(l) })
  return lines
}

describe('readSseLines', () => {
  it('delivers a line split across two reads whole', async () => {
    expect(await collect([enc('data: {"a":'), enc('1}\n')])).toEqual(['data: {"a":1}'])
  })

  it('does not drop a multi-byte character split across reads', async () => {
    const bytes = enc('data: é中\n') // 2-byte and 3-byte characters
    const lines = await collect([bytes.slice(0, 7), bytes.slice(7, 9), bytes.slice(9)])
    expect(lines).toEqual(['data: é中'])
  })

  it('delivers several lines from one read and the unterminated last line at the end', async () => {
    expect(await collect([enc('data: 1\n\ndata: 2\ndata: 3')])).toEqual(['data: 1', 'data: 2', 'data: 3'])
  })

  it('strips a carriage return and skips blank lines', async () => {
    expect(await collect([enc('data: 1\r\n\r\n')])).toEqual(['data: 1'])
  })

  it('stops reading when the handler returns false', async () => {
    const lines: string[] = []
    await readSseLines(readerOf([enc('data: 1\ndata: 2\n')]), (l) => { lines.push(l); return false })
    expect(lines).toEqual(['data: 1'])
  })

  it('cancels the stream when the handler stops it, and the lock can still be released', async () => {
    let cancelled = false
    const reader = new ReadableStream<Uint8Array>({
      pull(c) { c.enqueue(enc('data: 1\n')) },
      cancel() { cancelled = true }
    }).getReader()
    await readSseLines(reader, () => false)
    expect(cancelled).toBe(true)
    expect(() => reader.releaseLock()).not.toThrow()
  })

  it('cancels the stream when the handler throws, and the error reaches the caller', async () => {
    let cancelled = false
    const reader = new ReadableStream<Uint8Array>({
      pull(c) { c.enqueue(enc('data: 1\n')) },
      cancel() { cancelled = true }
    }).getReader()
    await expect(readSseLines(reader, () => { throw new Error('handler failed') })).rejects.toThrow('handler failed')
    expect(cancelled).toBe(true)
  })

  it('delivers a multi-line data field one line at a time, not joined', async () => {
    expect(await collect([enc('data: a\ndata: b\n')])).toEqual(['data: a', 'data: b'])
  })
})

describe('sseData / splitSseLines', () => {
  it('reads the payload with or without the space and ignores other lines', () => {
    expect(sseData('data: x')).toBe('x')
    expect(sseData('data:x')).toBe('x')
    expect(sseData(': keepalive')).toBeNull()
  })

  it('keeps the unfinished tail', () => {
    expect(splitSseLines('ab', 'c\nde')).toEqual({ lines: ['abc'], rest: 'de' })
  })
})
