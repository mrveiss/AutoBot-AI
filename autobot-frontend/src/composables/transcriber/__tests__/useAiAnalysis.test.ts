// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * useAiAnalysis.test.ts — transcriber AI-analysis SSE streaming.
 *
 * The composable streams an SSE response and accumulates `content`. It must
 * issue the request through the `fetchWithAuth` bridge (#12363 Phase 2) so the
 * JWT is attached, while keeping the raw `Response.body` reader available for
 * incremental parsing (no retrying/JSON-parsing convenience method).
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'

const fetchWithAuthMock = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: (...args: unknown[]) => fetchWithAuthMock(...args),
}))
vi.mock('@/config/ssot-config', () => ({
  getBackendUrl: () => '',
}))

// A static import: every piece of state lives inside each useAiAnalysis() call, so a
// per-test resetModules + dynamic import bought no isolation and put a cold module-graph
// load inside the 10s beforeEach, which timed out when the kit-related run was loaded.
import { useAiAnalysis } from '../useAiAnalysis'

/** Build a Response-like object whose body streams the given SSE chunks. */
function sseResponse(chunks: string[]): Response {
  const encoder = new TextEncoder()
  let i = 0
  return {
    ok: true,
    body: {
      getReader() {
        return {
          read() {
            if (i < chunks.length) {
              return Promise.resolve({ done: false, value: encoder.encode(chunks[i++]) })
            }
            return Promise.resolve({ done: true, value: undefined })
          },
          // A real ReadableStreamDefaultReader always has these; readSseLines cancels on [DONE].
          cancel() {
            i = chunks.length
            return Promise.resolve()
          },
          releaseLock() {},
        }
      },
    },
  } as unknown as Response
}

beforeEach(() => {
  fetchWithAuthMock.mockReset()
})

describe('useAiAnalysis', () => {
  it('streams SSE content through the auth bridge and accumulates it', async () => {
    fetchWithAuthMock.mockResolvedValue(
      sseResponse([
        'data: {"content":"Hello "}\n',
        'data: {"content":"world"}\n',
        'data: [DONE]\n',
      ]),
    )

    const { ask, content, streaming, activeAction } = useAiAnalysis(42)
    await ask({ action: 'summarize' })

    expect(fetchWithAuthMock).toHaveBeenCalledWith(
      '/api/transcriber/recordings/42/ai/ask',
      expect.objectContaining({ method: 'POST' }),
    )
    const opts = fetchWithAuthMock.mock.calls[0][1] as RequestInit
    expect(JSON.parse(opts.body as string)).toEqual({ action: 'summarize', custom_question: null })
    expect(content.value).toBe('Hello world')
    expect(streaming.value).toBe(false)
    expect(activeAction.value).toBe('summarize')
  })

  it('treats a refused request as a failure, not as an empty answer', async () => {
    fetchWithAuthMock.mockResolvedValue(
      new Response(JSON.stringify({ detail: 'No model is selected' }), {
        status: 409,
        headers: { 'content-type': 'application/json' },
      }),
    )

    const { ask, content, failure } = useAiAnalysis(1)
    await ask({ action: 'summarize' })

    expect(failure.value).toEqual({ code: null })
    expect(content.value).toBe('')
  })

  it.each([
    ['a stream event', () => sseResponse(['data: {"error":"server words","error_code":"chat_budget_exhausted"}\n'])],
    [
      'a refused request',
      () =>
        new Response(JSON.stringify({ detail: { error_code: 'chat_budget_exhausted', message: 'server words' } }), {
          status: 402,
          headers: { 'content-type': 'application/json' },
        }),
    ],
  ])('keeps the code of %s and none of its text', async (_kind, response) => {
    fetchWithAuthMock.mockResolvedValue(response())

    const { ask, failure } = useAiAnalysis(1)
    await ask({ action: 'summarize' })

    expect(failure.value).toEqual({ code: 'chat_budget_exhausted' })
  })

  it('passes the custom question only for the custom action', async () => {
    fetchWithAuthMock.mockResolvedValue(sseResponse(['data: [DONE]\n']))

    const { ask } = useAiAnalysis(7)
    await ask({ action: 'custom', customQuestion: 'What happened?' })

    const opts = fetchWithAuthMock.mock.calls[0][1] as RequestInit
    expect(JSON.parse(opts.body as string)).toEqual({
      action: 'custom',
      custom_question: 'What happened?',
    })
  })

  it('surfaces an SSE error frame into content', async () => {
    fetchWithAuthMock.mockResolvedValue(
      sseResponse(['data: {"error":"boom"}\n']),
    )

    const { ask, content, failure, streaming } = useAiAnalysis(1)
    await ask({ action: 'key_facts' })

    expect(failure.value).toEqual({ code: null })
    expect(content.value).toBe('')
    expect(streaming.value).toBe(false)
  })

  it('reports a stream that ends without its end marker, keeping the part received', async () => {
    fetchWithAuthMock.mockResolvedValue(sseResponse(['data: {"content":"partial"}\n']))

    const { ask, content, failure } = useAiAnalysis(1)
    await ask({ action: 'key_facts' })

    expect(failure.value).toEqual({ code: null })
    expect(content.value).toBe('partial')
  })

  it('reports a friendly message when the fetch rejects', async () => {
    fetchWithAuthMock.mockRejectedValue(new Error('network down'))

    const { ask, content, failure, streaming } = useAiAnalysis(1)
    await ask({ action: 'protocol' })

    expect(failure.value).toEqual({ code: null })
    expect(content.value).toBe('')
    expect(streaming.value).toBe(false)
  })
})
