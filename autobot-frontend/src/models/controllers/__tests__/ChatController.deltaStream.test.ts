// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #23258 / #23260: a delta stream renders the same reply as the cumulative stream, whole frames or split reads.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))
vi.mock('@/composables/useRequestQueue', () => ({
  requestQueue: { enqueue: vi.fn(({ fn }: { fn: () => unknown }) => fn()) }
}))
vi.mock('@/models/repositories', async () => {
  const mod = await import('../../repositories/ChatRepository')
  return { chatRepository: new mod.ChatRepository() }
})

import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'

type Frame = Record<string, unknown>
const frame = (content: string, mode?: string, seq?: number): Frame => ({
  type: 'response',
  content,
  metadata: { message_id: 'm1', ...(mode ? { content_mode: mode, seq } : {}) }
})
const wire = (frames: Frame[]) => frames.map((f) => `data: ${JSON.stringify(f)}\n`).join('')

/** A Response whose body yields `text` cut into reads of `size` bytes. */
function responseOf(text: string, size = text.length): Response {
  const bytes = new TextEncoder().encode(text)
  let at = 0
  const body = new ReadableStream<Uint8Array>({
    pull(c) {
      if (at >= bytes.length) return c.close()
      c.enqueue(bytes.slice(at, at + size))
      at += size
    }
  })
  return { body } as unknown as Response
}

const WORDS = Array.from({ length: 300 }, (_, i) => `word${i} `)

describe('ChatController consumes delta frames (#23258)', () => {
  let chat: ChatController
  let store: ReturnType<typeof useChatStore>

  beforeEach(() => {
    setActivePinia(createPinia())
    chat = new ChatController()
    store = useChatStore()
    store.createNewSession('A')
  })

  const run = async (text: string, size?: number) => {
    await chat.handleStreamingResponse(responseOf(text, size))
    return store.currentSession!.messages.map((m) => m.content)
  }
  const cumulative = () => WORDS.map((_, i) => frame(WORDS.slice(0, i + 1).join('')))
  const deltas = () => WORDS.map((w, i) => frame(w, 'delta', i + 1))
  const full = WORDS.join('')

  it('renders a long delta stream identically to the cumulative stream', async () => {
    const fromCumulative = await run(wire(cumulative()))
    setActivePinia(createPinia())
    chat = new ChatController()
    store = useChatStore()
    store.createNewSession('B')
    const fromDelta = await run(wire([...deltas(), frame(full, 'final', WORDS.length + 1)]))
    expect(fromDelta).toEqual(fromCumulative)
    expect(fromDelta).toEqual([full])
  })

  it('rebuilds the reply from out-of-order and duplicate seq frames', async () => {
    const d = deltas()
    const shuffled = [d[0], d[2], d[1], d[2], ...d.slice(3, 10).reverse(), d[9], ...d.slice(10)]
    expect(await run(wire(shuffled))).toEqual([full])
  })

  it('a final frame replaces what the deltas built', async () => {
    expect(await run(wire([frame('draft', 'delta', 1), frame('Final.', 'final', 2)]))).toEqual(['Final.'])
  })

  it('handles frames split across reads (one stream reader, #23260)', async () => {
    expect(await run(wire([...deltas(), frame(full, 'final', WORDS.length + 1)]), 7)).toEqual([full])
  })

  it('falls back to cumulative frames when the backend sends no content_mode', async () => {
    expect(await run(wire(cumulative()), 13)).toEqual([full])
  })

  it('an empty delta frame consumes its seq, so the next delta shows without waiting for final', async () => {
    expect(await run(wire([frame('', 'delta', 1), frame('a', 'delta', 2)]))).toEqual(['a'])
  })

  it('an empty delta after shown text does not stall the stream', async () => {
    expect(await run(wire([frame('a', 'delta', 1), frame('', 'delta', 2), frame('b', 'delta', 3)]))).toEqual(['ab'])
  })

  it('a lost seq followed by final renders the final text', async () => {
    expect(await run(wire([frame('a', 'delta', 1), frame('c', 'delta', 3), frame('abc', 'final', 4)]))).toEqual(['abc'])
  })

  it('an after_final replace frame replaces the final text', async () => {
    const replace = { ...frame('whole', 'replace', 3), metadata: { message_id: 'm1', content_mode: 'replace', seq: 3, after_final: true } }
    expect(await run(wire([frame('a', 'delta', 1), frame('a', 'final', 2), replace]))).toEqual(['whole'])
  })

  it('appends delta frames that carry no seq', async () => {
    const noSeq = (c: string): Frame => ({ type: 'response', content: c, metadata: { message_id: 'm1', content_mode: 'delta' } })
    expect(await run(wire([noSeq('a'), noSeq('b')]))).toEqual(['ab'])
  })

  it('an empty final for a message not shown yet creates no message and later deltas for it are ignored', async () => {
    expect(await run(wire([frame('', 'final', 1), frame('late', 'delta', 2)]))).toEqual([])
  })
})
