// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24279: a request that watches its upload goes over XHR, under the upload time limit.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClientBase, RequestTimeoutError } from '../ApiClientBase'
import { HttpError } from '../httpError'

const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }
const REQUEST_LIMIT_MS = 1000
const UPLOAD_LIMIT_MS = 5000

class Client extends ApiClientBase {
  constructor() {
    super(REQUEST_LIMIT_MS, logger as never)
  }
  protected uploadTimeout() { return UPLOAD_LIMIT_MS }
  protected resolveBaseUrl() { return '' }
  protected getAuthToken() { return null }
  protected isAuthEndpoint() { return false }
  protected handleUnauthorized() {}
}

/** An upload the server never answers; `abort` ends it as a browser's would. */
class SilentXhr {
  static last: SilentXhr | null = null
  upload = {}
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  open = vi.fn()
  setRequestHeader = vi.fn()
  send = vi.fn()
  abort = vi.fn(() => this.onabort?.())
  constructor() {
    SilentXhr.last = this
  }
}

describe('a watched upload', () => {
  const fetchMock = vi.fn()
  beforeEach(() => {
    SilentXhr.last = null
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('XMLHttpRequest', SilentXhr)
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('has the upload time limit, not the shorter one of an ordinary request', async () => {
    let failure: unknown = null
    const done = new Client().post('/up', new FormData(), { onUploadProgress: vi.fn() }).catch((e) => { failure = e })
    await vi.advanceTimersByTimeAsync(REQUEST_LIMIT_MS)
    expect(failure).toBeNull()
    await vi.advanceTimersByTimeAsync(UPLOAD_LIMIT_MS - REQUEST_LIMIT_MS)
    await done
    expect(failure).toBeInstanceOf(RequestTimeoutError)
    expect(SilentXhr.last?.abort).toHaveBeenCalled()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it.each([0, 600])('fails, and does not hang, on a load with status %i', async (status) => {
    const done = new Client().post('/up', new FormData(), { onUploadProgress: vi.fn() })
    const refused = expect(done).rejects.toBeInstanceOf(TypeError)
    await vi.advanceTimersByTimeAsync(0)
    Object.assign(SilentXhr.last as SilentXhr, { status, getAllResponseHeaders: () => '' })
    SilentXhr.last?.onload?.()
    await refused
  })

  it('keeps the ordinary time limit for a watched request with no body to send', async () => {
    fetchMock.mockImplementation((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(init.signal?.reason))
    }))
    let failure: unknown = null
    const done = new Client().post('/up', undefined, { onUploadProgress: vi.fn() }).catch((e) => { failure = e })
    await vi.advanceTimersByTimeAsync(REQUEST_LIMIT_MS)
    await done
    expect(failure).toBeInstanceOf(RequestTimeoutError)
    expect(SilentXhr.last).toBeNull()
  })

  it('leaves a request that watches nothing on fetch', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { headers: { 'content-type': 'application/json' } }))
    await new Client().post('/up', new FormData())
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(SilentXhr.last).toBeNull()
  })
})

/** An upload the server answers at once with `reply`, after reporting half of it sent. */
function answeringXhr(code: number, body: string) {
  return class extends SilentXhr {
    status = code
    statusText = ''
    response = body
    getAllResponseHeaders = () => 'content-type: application/json'
    send = vi.fn(() => {
      ;(this.upload as { onprogress?: (e: object) => void }).onprogress?.({ loaded: 1, total: 2, lengthComputable: true })
      this.onload?.()
    })
  }
}

describe('uploadFile (#24339)', () => {
  const file = new File(['x'], 'x.txt')
  afterEach(() => vi.unstubAllGlobals())

  it('refuses with the server\'s reason, as any call does', async () => {
    vi.stubGlobal('XMLHttpRequest', answeringXhr(413, '{"detail":"file too large"}'))
    const failure = await new Client().uploadFile('/up', file).catch((e) => e)
    expect(failure).toBeInstanceOf(HttpError)
    expect(failure).toMatchObject({ status: 413, detail: 'file too large' })
    expect(failure.message).toContain('file too large')
  })

  it('reports percent sent and resolves to the parsed body', async () => {
    vi.stubGlobal('XMLHttpRequest', answeringXhr(200, '{"id":"f1"}'))
    const progress = vi.fn()
    await expect(new Client().uploadFile('/up', file, progress)).resolves.toEqual({ id: 'f1' })
    expect(progress).toHaveBeenCalledWith(50)
  })

  it('resolves {success: true} for a 2xx body that is not JSON', async () => {
    vi.stubGlobal('XMLHttpRequest', answeringXhr(200, 'stored'))
    await expect(new Client().uploadFile('/up', file)).resolves.toEqual({ success: true })
  })

  it('is cut off at the upload time limit', async () => {
    vi.stubGlobal('XMLHttpRequest', SilentXhr)
    vi.useFakeTimers()
    let failure: unknown
    const done = new Client().uploadFile('/up', file).catch((e) => { failure = e })
    await vi.advanceTimersByTimeAsync(UPLOAD_LIMIT_MS - 1)
    expect(failure).toBeUndefined()
    await vi.advanceTimersByTimeAsync(1)
    await done
    expect(failure).toBeInstanceOf(RequestTimeoutError)
    vi.useRealTimers()
  })
})
