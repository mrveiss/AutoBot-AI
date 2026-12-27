// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// A server that sends headers and then goes silent must not keep a request waiting without end (#23996).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { ApiRepository } from '../ApiRepository'
import { ChatRepository } from '../ChatRepository'
import apiEndpointMapper from '@/utils/ApiEndpointMapper.js'

vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))

const LIMIT = 1000

/** An Error by class too: jsdom's DOMException is not one here, while the browser's is. */
const abortError = () => Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' })

/** What `fetch` gives: a body fed by `feed`, which fails the way the browser's does when the signal aborts. */
function serve(contentType: string, feed: (body: ReadableStreamDefaultController<Uint8Array>) => void): void {
  vi.mocked(fetchWithAuth).mockImplementation(async (_url, init) => {
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        const onAbort = () => controller.error(abortError())
        init?.signal?.addEventListener('abort', onAbort)
        feed(controller)
      },
    })
    return new Response(body, { status: 200, headers: { 'content-type': contentType } })
  })
}

const part = (text: string) => new TextEncoder().encode(text)

/** Six parts, each well inside the limit, together three times as long as it. */
function slowButSteady(body: ReadableStreamDefaultController<Uint8Array>): void {
  let sent = 0
  const timer = setInterval(() => {
    body.enqueue(part('x'))
    if (++sent === 6) {
      clearInterval(timer)
      body.close()
    }
  }, LIMIT / 2)
}

function repository(): ApiRepository {
  const repo = new ApiRepository()
  repo.setTimeout(LIMIT)
  return repo
}

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

describe('ApiRepository, once the headers have arrived', () => {
  it('ends a reply whose body stalls as a timeout', async () => {
    serve('application/json', (body) => body.enqueue(part('{"half":')))
    const outcome = repository().get('/x').catch((error: Error) => error.message)
    await vi.advanceTimersByTimeAsync(LIMIT + 1)
    expect(await outcome).toBe(`Request timeout: GET /x got no data for ${LIMIT}ms`)
  })

  it('does not cut off a download that is slow but steady', async () => {
    serve('application/octet-stream', slowButSteady)
    const outcome = repository().get<Blob>('/export')
    await vi.advanceTimersByTimeAsync(LIMIT * 4)
    expect((await outcome).data.size).toBe(6)
  })

  it('returns a stream unread, and leaves it alone however long it is silent', async () => {
    serve('text/event-stream', () => {})
    const { data } = await repository().get<Response>('/stream')
    await vi.advanceTimersByTimeAsync(LIMIT * 10)
    expect(data.bodyUsed).toBe(false)
    expect(vi.mocked(fetchWithAuth).mock.calls[0][1]?.signal?.aborted).toBe(false)
  })

  it('leaves no timer behind', async () => {
    serve('application/json', (body) => {
      body.enqueue(part('{"a":1}'))
      body.close()
    })
    expect((await repository().get('/x')).data).toEqual({ a: 1 })
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('ChatRepository, once the headers have arrived', () => {
  it('ends a reply whose body stalls', async () => {
    serve('application/json', (body) => body.enqueue(part('{"half":')))
    const request = (new ChatRepository() as unknown as {
      _request: (method: string, url: string, data?: unknown, config?: { timeout: number }) => Promise<unknown>
    })._request('GET', '/x', undefined, { timeout: LIMIT })
    const outcome = request.catch((error: Error) => error.name)
    await vi.advanceTimersByTimeAsync(LIMIT + 1)
    expect(await outcome).toBe('AbortError')
  })

  it.each([
    ['getChatMessages', (repo: ChatRepository) => repo.getChatMessages('chat-1')],
    ['getChatHistory', (repo: ChatRepository) => repo.getChatHistory()],
  ])('%s fails with it, and does not answer with an empty history', async (_name, read) => {
    serve('application/json', (body) => body.enqueue(part('{"half":')))
    const outcome = read(new ChatRepository()).catch((error: Error) => error.name)
    await vi.advanceTimersByTimeAsync(60_001) // the repository's own limit
    expect(await outcome).toBe('AbortError')
  })

  it.each([403, 404])('passes on a %i for the messages of a chat, which its caller tells apart by status', async (status) => {
    vi.mocked(fetchWithAuth).mockResolvedValue(new Response('{}', { status }))
    await expect(new ChatRepository().getChatMessages('chat-1')).rejects.toMatchObject({ status })
  })
})

describe('ApiEndpointMapper, once the headers have arrived', () => {
  it('falls back when the body stalls', async () => {
    serve('application/json', (body) => body.enqueue(part('{"half":')))
    const outcome = apiEndpointMapper.fetchWithFallback('/api/stalled', { timeout: LIMIT })
    await vi.advanceTimersByTimeAsync(LIMIT + 1)
    expect(await outcome).toMatchObject({ fallback: true, status: 503 })
  })
})
