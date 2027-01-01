// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #22388: the one streaming send. The body it really sends is compiled against the request model that
 * the generated api.ts declares for POST /api/chat/stream, so a body that diverges fails here.
 */
import { resolve } from 'node:path'
import ts from 'typescript'
import { describe, expect, it, vi } from 'vitest'

import { ApiClient } from '@/utils/ApiClient'

// Never written to disk: the compiler host serves it from memory, next to `types/`.
const VIRTUAL = resolve(__dirname, '../../__chat_stream_contract__.ts')

/** The type errors of `body` used as the route's request body; empty when it fits. */
function typeErrors(body: unknown): string[] {
  const source = [
    "import type { paths } from './types/generated/api'",
    "type Body = NonNullable<paths['/api/chat/stream']['post']['requestBody']>['content']['application/json']",
    `export const sent: Body = ${JSON.stringify(body)}`,
  ].join('\n')
  const options: ts.CompilerOptions = {
    strict: true,
    noEmit: true,
    skipLibCheck: true,
    types: [],
    target: ts.ScriptTarget.ESNext,
    module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler,
  }
  const host = ts.createCompilerHost(options)
  const fileExists = host.fileExists.bind(host)
  const getSourceFile = host.getSourceFile.bind(host)
  host.fileExists = (file) => file === VIRTUAL || fileExists(file)
  host.getSourceFile = (file, language, ...rest) =>
    file === VIRTUAL ? ts.createSourceFile(file, source, language, true) : getSourceFile(file, language, ...rest)
  const program = ts.createProgram([VIRTUAL], options, host)
  return ts
    .getPreEmitDiagnostics(program, program.getSourceFile(VIRTUAL))
    .map((diagnostic) => ts.flattenDiagnosticMessageText(diagnostic.messageText, '\n'))
}

function clientReplying(reply: Response) {
  const client = new ApiClient()
  const send = vi.spyOn(client, 'rawRequest').mockResolvedValue(reply)
  return { client, send }
}

const STREAM = 'data: {"type":"response","content":"Hi"}\n\ndata: not json\n\ndata: [DONE]\n\n'

describe('ApiClient.sendStreamingMessage (#22388)', () => {
  it('posts a body that fits the generated request model of the route', { timeout: 120_000 }, async () => {
    const { client, send } = clientReplying(new Response(STREAM))

    await client.sendStreamingMessage('hello', 'chat-1')

    const [endpoint, init] = send.mock.calls[0]
    expect(endpoint).toBe('/api/chat/stream')
    expect(init?.method).toBe('POST')
    expect(init?.body).toMatchObject({ content: 'hello', session_id: 'chat-1' })
    expect(typeErrors(init?.body)).toEqual([])
  })

  it('known-bad control: the old repository body does not fit', { timeout: 120_000 }, () => {
    const errors = typeErrors({ message: 'hello', chat_id: 'chat-1', stream: true })

    expect(errors.join('\n')).toMatch(/message/)
  })

  it('hands each JSON frame to the caller and skips [DONE] and unreadable frames', async () => {
    const { client } = clientReplying(new Response(STREAM))
    const frames: unknown[] = []

    await client.sendStreamingMessage('hello', 'chat-1', (frame) => frames.push(frame))

    expect(frames).toEqual([{ type: 'response', content: 'Hi' }])
  })

  it('throws on a refused request', async () => {
    const { client } = clientReplying(new Response('{"detail":"no"}', { status: 422 }))

    await expect(client.sendStreamingMessage('hello', 'chat-1')).rejects.toMatchObject({ status: 422 })
  })
})
