// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect } from 'vitest'
import { HttpError, detailText, extractErrorInfo, httpErrorFrom, httpErrorText, isHttpClientError, isHttpError, parseJsonBody } from '../httpError'

describe('HttpError', () => {
  it('keeps the message every existing check reads, and adds status and details', () => {
    const e = new HttpError(404, 'Not found', { detail: 'No such node' })
    expect(e).toBeInstanceOf(Error)
    expect(e.message).toBe('HTTP 404: Not found')
    expect(e.message.includes('HTTP 4')).toBe(true)
    expect(e.status).toBe(404)
    expect(e.details).toEqual({ detail: 'No such node' })
    expect(e.detail).toBe('No such node')
  })

  it('reads a string detail as is and a missing one as null', () => {
    expect(new HttpError(409, 'x', { detail: 'Name taken' }).detail).toBe('Name taken')
    expect(new HttpError(500, 'x').detail).toBeNull()
  })

  it('reads the standard error envelope as its message, never as JSON (#22965)', () => {
    const envelope = { error: { message: 'Multi-modal processing failed', code: 'MULTIMODAL_1', category: 'server_error', trace_id: 't' } }
    expect(new HttpError(500, 'x', { detail: envelope }).detail).toBe('Multi-modal processing failed')
    expect(HttpError.withDetail(500, 'x', envelope).message).toBe('Multi-modal processing failed')
  })

  it('reads any other object detail as null, never as JSON (#22965)', () => {
    expect(new HttpError(422, 'x', { detail: [{ loc: ['body'] }] }).detail).toBeNull()
    expect(new HttpError(422, 'x', { detail: [{ code: 1 }, null] }).detail).toBeNull()
    expect(new HttpError(500, 'x', { detail: { code: 'WIP' } }).detail).toBeNull()
    expect(new HttpError(500, 'x', { detail: { error: { code: 'X' } } }).detail).toBeNull()
  })

  it('joins FastAPI validation messages, prefixing the last loc element (#22965)', () => {
    const detail = [
      { loc: ['body', 'name'], msg: 'field required', type: 'missing' },
      { loc: ['body', 'items', 0], msg: 'bad value', type: 'x' },
      { msg: 'no loc' },
    ]
    expect(new HttpError(422, 'x', { detail }).detail).toBe('name: field required; 0: bad value; no loc')
    expect(detailText([{ msg: 'bad' }])).toBe('bad')
  })

  it('withDetail with an unreadable object keeps the status message and the details', () => {
    const e = HttpError.withDetail(500, 'Server Error', { code: 'WIP' })
    expect(e.message).toBe('HTTP 500: Server Error')
    expect(e.details).toEqual({ detail: { code: 'WIP' } })
  })

  it('detailText reads strings and envelopes only', () => {
    expect(detailText('plain')).toBe('plain')
    expect(detailText({ error: { message: 'm' } })).toBe('m')
    expect(detailText({ error: { message: '' } })).toBeNull()
    expect(detailText({ message: 'm' })).toBeNull()
    expect(detailText(null)).toBeNull()
  })

  it('withDetail shows the detail text exactly and keeps status and details', () => {
    const e = HttpError.withDetail(409, 'Conflict', 'Name already taken')
    expect(isHttpError(e)).toBe(true)
    expect(e.message).toBe('Name already taken')
    expect(e.status).toBe(409)
    expect(e.details).toEqual({ detail: 'Name already taken' })
    expect(e.detail).toBe('Name already taken')
  })

  it('withDetail without a detail is the usual HttpError message', () => {
    expect(HttpError.withDetail(500, 'Server Error').message).toBe('HTTP 500: Server Error')
    expect(HttpError.withDetail(500, undefined, null).message).toBe('HTTP 500')
    expect(HttpError.withDetail(500, undefined, null).details).toBeNull()
  })

  it('narrows only real HttpErrors', () => {
    expect(isHttpError(new HttpError(500, 'x'))).toBe(true)
    expect(isHttpError(new Error('HTTP 500: x'))).toBe(false)
    expect(isHttpError(null)).toBe(false)
  })
})

const res = (status: number, body: string | null, type = 'application/json', statusText = '') =>
  new Response(body, { status, statusText, headers: type ? { 'content-type': type } : {} })

describe('HttpError message without a status text', () => {
  it('renders a bare status for an empty message', () => {
    expect(new HttpError(502, '').message).toBe('HTTP 502')
  })
  it('renders a bare status for an undefined message', () => {
    expect(new HttpError(502, undefined).message).toBe('HTTP 502')
  })
})

describe('isHttpClientError', () => {
  it('is true for 4xx HttpErrors only', () => {
    expect(isHttpClientError(new HttpError(404, 'x'))).toBe(true)
    expect(isHttpClientError(new HttpError(500, 'x'))).toBe(false)
    expect(isHttpClientError(new Error('HTTP 404: x'))).toBe(false)
  })
})

describe('extractErrorInfo / httpErrorFrom', () => {
  it('takes error, then message, then detail from a JSON body', async () => {
    expect((await extractErrorInfo(res(400, '{"error":"e","detail":"d"}'))).message).toBe('e')
    expect((await extractErrorInfo(res(400, '{"message":"m"}'))).message).toBe('m')
    expect((await extractErrorInfo(res(422, '{"detail":[{"msg":"bad"}]}'))).message).toBe('bad')
    expect((await extractErrorInfo(res(500, '{"detail":{"error":{"message":"env","code":"C"}}}'))).message).toBe('env')
  })

  it('reads the message of a top-level error envelope', async () => {
    const info = await extractErrorInfo(res(500, '{"error":{"message":"Disk full","code":"E_DISK"}}'))
    expect(info.message).toBe('Disk full')
    expect(info.message).not.toContain('{')
  })

  it('never renders an unrecognized object as JSON: it reads as the status text, or a generic message', async () => {
    for (const body of ['{"other":1}', '{"error":{"code":"E"}}', '{"detail":[{"loc":["body"]}]}']) {
      const withText = await extractErrorInfo(res(400, body, 'application/json', 'Bad Request'))
      expect(withText.message).toBe('Bad Request')
      expect(withText.message).not.toContain('{')
      const bare = await extractErrorInfo(res(400, body))
      expect(bare.message).not.toContain('{')
    }
  })

  it('falls back to statusText with no details when the body is not JSON', async () => {
    expect(await extractErrorInfo(res(502, 'gateway down', 'text/plain', 'Bad Gateway'))).toEqual({
      status: 502,
      message: 'Bad Gateway',
      details: null,
    })
  })

  it('builds the HttpError a client throws', async () => {
    const e = await httpErrorFrom(res(404, '{"detail":"No such node"}'))
    expect(e.message).toBe('HTTP 404: No such node')
    expect(e.status).toBe(404)
    expect(e.detail).toBe('No such node')
  })
})

describe('HttpError.code', () => {
  it('reads a coded detail and is null for a text detail, an envelope or no body', () => {
    expect(new HttpError(409, 'held', { detail: { code: 'voice.in_use', message: 'm' } }).code).toBe('voice.in_use')
    expect(new HttpError(404, 'gone', { detail: 'Voice not found' }).code).toBeNull()
    expect(new HttpError(500, 'boom', { error: { code: 'C' } }).code).toBeNull()
    expect(new HttpError(409, 'held', { detail: { code: 7 } }).code).toBeNull()
    expect(new HttpError(500).code).toBeNull()
  })
})

describe('parseJsonBody', () => {
  it('reads JSON, and a 204 or non-JSON body as {}', async () => {
    expect(await parseJsonBody(res(200, '{"a":1}'))).toEqual({ a: 1 })
    expect(await parseJsonBody(res(204, null, ''))).toEqual({})
    expect(await parseJsonBody(res(200, 'ok', 'text/plain'))).toEqual({})
  })
})

describe('httpErrorText', () => {
  it('shows the backend detail, never the raw HTTP text', () => {
    expect(httpErrorText(new HttpError(500, 'boom', { detail: 'Quota exceeded' }), 'fb')).toBe('Quota exceeded')
    expect(httpErrorText(new HttpError(500, 'boom'), 'fb')).toBe('fb')
    const envelope = { error: { message: 'Processing failed', code: 'C', category: 'server_error', trace_id: 't' } }
    expect(httpErrorText(new HttpError(500, 'boom', { detail: envelope }), 'fb')).toBe('Processing failed')
    expect(httpErrorText(new HttpError(500, 'boom', { detail: { code: 'WIP' } }), 'fb')).toBe('fb')
  })

  it('uses the message of a plain Error, else the fallback', () => {
    expect(httpErrorText(new Error('network down'), 'fb')).toBe('network down')
    expect(httpErrorText(new Error(''), 'fb')).toBe('fb')
    expect(httpErrorText('x', 'fb')).toBe('fb')
  })
})
