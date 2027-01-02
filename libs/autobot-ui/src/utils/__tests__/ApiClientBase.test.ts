// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { afterEach, beforeEach, describe, expect, expectTypeOf, it, vi } from 'vitest'
import { AbsoluteEndpointError, ApiClientBase, RequestTimeoutError, fillPathParams, parseRetryAfterMs, withQuery, type TransportRequestOptions } from '../ApiClientBase'
import { HttpError } from '../httpError'

const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }

class TestClient extends ApiClientBase<TransportRequestOptions> {
  token: string | null = 'tok'
  unauthorized = vi.fn()
  constructor() {
    super(1000, logger as never)
  }
  protected resolveBaseUrl() { return 'http://base' }
  protected getAuthToken() { return this.token }
  protected isAuthEndpoint(endpoint: string) { return endpoint.includes('/auth/') }
  protected handleUnauthorized(endpoint: string, attached: boolean) { this.unauthorized(endpoint, attached) }
}

class ProxyClient extends TestClient {
  protected resolveBaseUrl() { return '' }
}

class TrustingClient extends ProxyClient {
  protected isTrustedAbsoluteEndpoint() { return true }
}

const FOREIGN_ENDPOINTS = [
  'https://evil.example/x', 'HTTP://evil.example/x', 'HtTpS://evil.example/x', 'ftp://evil.example/x',
  'javascript:alert(1)', '//evil.example/x', '/\\evil.example/x', '\\\\evil.example/x', '\\/evil.example/x',
  '  https://evil.example/x', '\thttps://evil.example/x', 'ht\ntps://evil.example/x', '\n//evil.example/x',
]

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } })

describe('ApiClientBase', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  beforeEach(() => {
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    Object.values(logger).forEach((fn) => fn.mockClear())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('sends the bearer, the base URL and the query params', async () => {
    fetchMock.mockResolvedValue(json({ ok: 1 }))
    const result = await new TestClient().get('/x', { params: { a: 1, b: null, c: 'z' } })
    expect(result).toEqual({ ok: 1 })
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('http://base/x?a=1&c=z')
    expect(init.headers.Authorization).toBe('Bearer tok')
  })

  it('runs the 401 policy with whether a token was attached, and never on an auth endpoint', async () => {
    fetchMock.mockImplementation(async () => json({}, 401))
    const client = new TestClient()
    await client.rawRequest('/x')
    client.token = null
    await client.rawRequest('/y')
    await client.rawRequest('/auth/login')
    expect(client.unauthorized.mock.calls).toEqual([['/x', true], ['/y', false]])
  })

  it('keepSessionOn401 (per call or per client) skips the 401 policy', async () => {
    fetchMock.mockImplementation(async () => json({}, 401))
    const client = new TestClient()
    await client.rawRequest('/a', { keepSessionOn401: true })
    client.setKeepSessionOn401(true)
    await client.rawRequest('/b')
    expect(client.unauthorized).not.toHaveBeenCalled()
  })

  it('passes keepalive and credentials to fetch, and leaves both out when the caller gives none', async () => {
    fetchMock.mockImplementation(async () => new Response(null, { status: 204 }))
    const client = new TestClient()
    await client.delete('/a', { keepalive: true, credentials: 'include' })
    await client.delete('/b')
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: 'DELETE', keepalive: true, credentials: 'include' })
    expect(fetchMock.mock.calls[1][1]).not.toHaveProperty('keepalive')
    expect(fetchMock.mock.calls[1][1]).not.toHaveProperty('credentials')
  })

  it('does not retry a 4xx GET and throws an HttpError carrying the status', async () => {
    fetchMock.mockImplementation(async () => json({ detail: 'nope' }, 404))
    await expect(new TestClient().get('/x')).rejects.toMatchObject({ status: 404 })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(logger.warn).toHaveBeenCalledTimes(1)
  })

  it('retries a 5xx GET up to maxRetries and stays quiet with suppressErrorLog', async () => {
    fetchMock.mockImplementation(async () => json({}, 500))
    await expect(new TestClient().get('/x', { maxRetries: 2, suppressErrorLog: true })).rejects.toBeInstanceOf(HttpError)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(logger.warn).not.toHaveBeenCalled()
  })

  it('stops retrying a GET once the caller aborts its signal (#23455)', async () => {
    const caller = new AbortController()
    fetchMock.mockImplementation(async () => {
      caller.abort() // e.g. the user signed out while the first attempt was answering
      return json({}, 500)
    })
    const options = { maxRetries: 3, suppressErrorLog: true, signal: caller.signal }
    await expect(new TestClient().get('/x', options)).rejects.toBeDefined()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('returns the body as text for responseType text', async () => {
    fetchMock.mockResolvedValue(new Response('plain', { status: 200 }))
    expect(await new TestClient().get('/x', { responseType: 'text' })).toBe('plain')
  })

  it('reads a 204 POST as an empty object', async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }))
    expect(await new TestClient().post('/x', { a: 1 })).toEqual({})
    expect(fetchMock.mock.calls[0][1].body).toBe('{"a":1}')
  })

  it('drops Content-Type for FormData so the browser sets the boundary', async () => {
    fetchMock.mockResolvedValue(json({}))
    await new TestClient().post('/x', new FormData())
    expect(fetchMock.mock.calls[0][1].headers['Content-Type']).toBeUndefined()
  })

  it('reports a timeout by its own message', async () => {
    fetchMock.mockImplementation((_u: string, init: RequestInit) => new Promise((_r, reject) => {
      init.signal!.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })))
    }))
    await expect(new TestClient().rawRequest('/x', { timeout: 5 })).rejects.toThrow('Request timeout after 5ms')
  })

  it('rejects a timed-out request with a RequestTimeoutError carrying the budget', async () => {
    fetchMock.mockImplementation((_u: string, init: RequestInit) => new Promise((_r, reject) => {
      init.signal!.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })))
    }))
    const error = await new TestClient().rawRequest('/x', { timeout: 5 }).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(RequestTimeoutError)
    expect((error as RequestTimeoutError).message).toBe('Request timeout after 5ms')
    expect((error as RequestTimeoutError).timeoutMs).toBe(5)
  })

  it('passes a caller abort through as the AbortError', async () => {
    const controller = new AbortController()
    controller.abort()
    fetchMock.mockImplementation(async (_u: string, init: RequestInit) => {
      if (init.signal!.aborted) throw Object.assign(new Error('aborted'), { name: 'AbortError' })
      return json({})
    })
    await expect(new TestClient().rawRequest('/x', { signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' })
  })

  describe.each([['a proxy-mode (empty base URL) client', ProxyClient], ['a client with a base URL', TestClient]])('%s', (_name, Client) => {
    it.each(FOREIGN_ENDPOINTS)('refuses %j without any request, so no Authorization header leaves', async (endpoint) => {
      const client = new Client()
      await expect(client.rawRequest(endpoint)).rejects.toBeInstanceOf(AbsoluteEndpointError)
      await expect(client.get(endpoint)).rejects.toBeInstanceOf(AbsoluteEndpointError)
      await expect(client.post(endpoint, {})).rejects.toBeInstanceOf(AbsoluteEndpointError)
      await expect(client.uploadFile(endpoint, new File(['x'], 'x.txt'))).rejects.toBeInstanceOf(AbsoluteEndpointError)
      expect(fetchMock).not.toHaveBeenCalled()
    })

    it('does not retry or log a refused GET', async () => {
      await expect(new Client().get('//evil.example/x')).rejects.toBeInstanceOf(AbsoluteEndpointError)
      expect(logger.warn).not.toHaveBeenCalled()
    })

    it.each(['/api/x', '/api/x?next=https://ok.example', '/a//b', '/api/x:y'])('still sends the bearer on %s', async (endpoint) => {
      fetchMock.mockResolvedValue(json({}))
      await new Client().rawRequest(endpoint)
      expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe('Bearer tok')
    })
  })

  describe('isTrustedAbsoluteEndpoint hook (#20053)', () => {
    it('defaults to refusing every scheme: endpoint (covered by the foreign-endpoint cases above)', async () => {
      await expect(new TestClient().get('https://api.example/x')).rejects.toBeInstanceOf(AbsoluteEndpointError)
      expect(fetchMock).not.toHaveBeenCalled()
    })

    it('lets an override admit a scheme: endpoint through get, rawRequest and uploadFile', async () => {
      fetchMock.mockResolvedValue(json({}))
      const client = new TrustingClient()
      await client.get('https://api.example/x')
      await client.rawRequest('https://api.example/x')
      expect(fetchMock).toHaveBeenCalledTimes(2)
      expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe('Bearer tok')
      const opened: string[] = []
      vi.stubGlobal('XMLHttpRequest', class {
        upload = {}
        status = 200
        responseText = '{}'
        open(_method: string, url: string) { opened.push(url) }
        setRequestHeader() {}
        send() { (this as unknown as { onload: () => void }).onload() }
      })
      await client.uploadFile('https://api.example/up', new File(['x'], 'x.txt'))
      expect(opened).toEqual(['https://api.example/up'])
      vi.unstubAllGlobals()
    })

    it.each(['//evil.example/x', '/\\evil.example/x', '\\\\evil.example/x', '\n//evil.example/x'])(
      'never consults the override for %j: protocol-relative and backslash forms stay refused',
      async (endpoint) => {
        const client = new TrustingClient()
        await expect(client.get(endpoint)).rejects.toBeInstanceOf(AbsoluteEndpointError)
        await expect(client.rawRequest(endpoint)).rejects.toBeInstanceOf(AbsoluteEndpointError)
        expect(fetchMock).not.toHaveBeenCalled()
      }
    )
  })
})

describe('withQuery and parseRetryAfterMs', () => {
  it('keeps an existing query and skips empty params', () => {
    expect(withQuery('/x?a=1', { b: 2, c: undefined })).toBe('/x?a=1&b=2')
    expect(withQuery('/x', { b: null })).toBe('/x')
  })

  it('serialises an array as repeated keys, not a comma list (FastAPI List[str])', () => {
    expect(withQuery('/x', { a: ['red', 'blue'], n: 1 })).toBe('/x?a=red&a=blue&n=1')
    expect(withQuery('/x', { a: [] })).toBe('/x')
    expect(withQuery('/x?z=1', { a: ['r b'] })).toBe('/x?z=1&a=r+b')
  })

  it('reads delta-seconds and dates, and treats junk as 0', () => {
    expect(parseRetryAfterMs('3')).toBe(3000)
    expect(parseRetryAfterMs('Wed, 21 Oct 2015 07:28:10 GMT', Date.parse('Wed, 21 Oct 2015 07:28:00 GMT'))).toBe(10_000)
    expect(parseRetryAfterMs('junk')).toBe(0)
    expect(parseRetryAfterMs(null)).toBe(0)
  })
})

// A small openapi-typescript-shaped contract: the kit never imports an app's generated file.
interface Item { id: string; name: string }
interface FixturePaths {
  '/api/items': {
    get: { parameters: { query?: { limit?: number; q?: string }; path?: never }; requestBody?: never; responses: { 200: { content: { 'application/json': Item[] } } } }
    post: { parameters: { query?: never; path?: never }; requestBody: { content: { 'application/json': { name: string } } }; responses: { 201: { content: { 'application/json': Item } } } }
    delete?: never
  }
  '/api/items/{item_id}': {
    get: { parameters: { query?: never; path: { item_id: string } }; requestBody?: never; responses: { 200: { content: { 'application/json': Item } } } }
    delete: { parameters: { query?: never; path: { item_id: string } }; requestBody?: never; responses: { 204: { content?: never } } }
  }
  '/api/search': {
    get: { parameters: { query: { tags: string[]; limit?: number }; path?: never }; requestBody?: never; responses: { 200: { content: { 'application/json': Item[] } } } }
  }
  '/api/maybe': {
    get: { parameters: { query?: never; path?: never }; requestBody?: never; responses: { 200: { content: { 'text/csv': string } }; 204: { content?: never } } }
    post: { parameters: { query?: never; path?: never }; requestBody?: never; responses: { 200: { content: { 'application/json': Item } }; 204: { content?: never } } }
  }
  '/api/items/{item_id}/export': {
    get: { parameters: { query?: never; path: { item_id: string } }; requestBody?: never; responses: { 200: { content: { 'text/csv': string } } } }
  }
}

class TypedClient extends ApiClientBase<TransportRequestOptions, FixturePaths> {
  constructor() {
    super(1000, logger as never)
  }
  protected resolveBaseUrl() { return 'http://base' }
  protected getAuthToken() { return 'tok' }
  protected isAuthEndpoint() { return false }
  protected handleUnauthorized() {}
}

describe('ApiClientBase typed call layer', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  beforeEach(() => {
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    Object.values(logger).forEach((fn) => fn.mockClear())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('substitutes and URL-encodes path params', async () => {
    fetchMock.mockResolvedValue(json({ id: 'a b/c', name: 'n' }))
    await new TypedClient().call('get', '/api/items/{item_id}', { path: { item_id: 'a b/c' } })
    expect(fetchMock.mock.calls[0][0]).toBe('http://base/api/items/a%20b%2Fc')
  })

  it('refuses a path param the template does not name', () => {
    expect(() => fillPathParams('/api/items/{item_id}', { item_id: 1, extra: 2 })).toThrow('Unused path parameter(s) "extra"')
    expect(() => fillPathParams('/api/items', { id: 1 })).toThrow('Unused path parameter(s) "id"')
  })

  it('a 204 resolves undefined; a non-JSON reply throws and points at callRaw', async () => {
    const client = new TypedClient()
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }))
    await expect(client.call('delete', '/api/items/{item_id}', { path: { item_id: '1' } })).resolves.toBeUndefined()
    fetchMock.mockResolvedValue(new Response('a,b', { status: 200, headers: { 'content-type': 'text/csv' } }))
    // The type forbids this call; the cast is the point: a server that lies about its type must not become `{}`.
    const loose = client as unknown as { call: (m: string, p: string, i: unknown) => Promise<unknown> }
    const get = loose.call('get', '/api/items/{item_id}', { path: { item_id: '1' }, maxRetries: 1, suppressErrorLog: true })
    await expect(get).rejects.toThrow(/callRaw/)
    fetchMock.mockResolvedValue(new Response('ok', { status: 200 }))
    await expect(loose.call('post', '/api/items', { body: {} })).rejects.toThrow(/use callRaw\(\)/)
  })

  it('sends an array query value as repeated keys', async () => {
    fetchMock.mockResolvedValue(json([]))
    await new TypedClient().call('get', '/api/search', { query: { tags: ['red', 'blue'] } })
    expect(fetchMock.mock.calls[0][0]).toBe('http://base/api/search?tags=red&tags=blue')
  })

  it('labels a Blob body with its own media type, or none; never JSON', async () => {
    fetchMock.mockResolvedValue(json({}))
    const client = new TypedClient()
    await client.rawRequest('/x', { method: 'POST', body: new Blob(['zip'], { type: 'application/zip' }) })
    expect(fetchMock.mock.calls[0][1].headers['Content-Type']).toBe('application/zip')
    await client.rawRequest('/x', { method: 'POST', body: new Blob(['raw']) })
    expect(fetchMock.mock.calls[1][1].headers['Content-Type']).toBeUndefined()
    await client.rawRequest('/x', { method: 'POST', body: new Blob(['raw']), headers: { 'Content-Type': 'application/x-tar' } })
    expect(fetchMock.mock.calls[2][1].headers['Content-Type']).toBe('application/x-tar')
    await client.rawRequest('/x', { method: 'POST', body: { a: 1 } })
    expect(fetchMock.mock.calls[3][1].headers['Content-Type']).toBe('application/json')
  })

  it('refuses a request whose path param is missing', () => {
    expect(() => fillPathParams('/api/items/{item_id}', {})).toThrow('Missing path parameter "item_id"')
    expect(fillPathParams('/a/{x}/b/{y}', { x: 1, y: 'z' })).toBe('/a/1/b/z')
  })

  it('leaves a run of unbalanced opening braces as it is, in linear time (#12363)', () => {
    const hostile = '{'.repeat(100_000)
    const started = performance.now()
    expect(fillPathParams(hostile, undefined)).toBe(hostile)
    expect(performance.now() - started).toBeLessThan(500)
  })

  it('fills a plain placeholder inside a path (#12363)', () => {
    expect(fillPathParams('/a/{x}/b', { x: 1 })).toBe('/a/1/b')
  })

  it('routes query through withQuery and skips null/undefined', async () => {
    fetchMock.mockResolvedValue(json([]))
    await new TypedClient().call('get', '/api/items', { query: { limit: 5, q: undefined } })
    expect(fetchMock.mock.calls[0][0]).toBe('http://base/api/items?limit=5')
  })

  it('sends a JSON body with the upper-cased method and returns the parsed body', async () => {
    fetchMock.mockResolvedValue(json({ id: '1', name: 'n' }, 201))
    const created = await new TypedClient().call('post', '/api/items', { body: { name: 'n' } })
    expect(created).toEqual({ id: '1', name: 'n' })
    const [, init] = fetchMock.mock.calls[0]
    expect(init.method).toBe('POST')
    expect(init.body).toBe('{"name":"n"}')
  })

  it('retries a failing GET but sends a failing POST once', async () => {
    fetchMock.mockImplementation(async () => json({}, 500))
    const client = new TypedClient()
    await expect(client.call('get', '/api/items', { maxRetries: 2, suppressErrorLog: true })).rejects.toBeInstanceOf(HttpError)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    fetchMock.mockClear()
    await expect(client.call('post', '/api/items', { body: { name: 'n' } })).rejects.toBeInstanceOf(HttpError)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('callRaw returns the Response without throwing on non-2xx', async () => {
    fetchMock.mockResolvedValue(new Response('a,b', { status: 404 }))
    const response = await new TypedClient().callRaw('get', '/api/items/{item_id}/export', { path: { item_id: '7' } })
    expect(response).toBeInstanceOf(Response)
    expect(response.status).toBe(404)
    expect(fetchMock.mock.calls[0][0]).toBe('http://base/api/items/7/export')
  })

  it('types the call from the contract and rejects a wrong path, method or body at compile time', () => {
    const client = new TypedClient()
    type ListCall = ReturnType<typeof client.call<'/api/items', 'get'>>
    expectTypeOf<ListCall>().resolves.toEqualTypeOf<Item[]>()
    type CreateCall = ReturnType<typeof client.call<'/api/items', 'post'>>
    expectTypeOf<CreateCall>().resolves.toEqualTypeOf<Item>()
    type DeleteCall = ReturnType<typeof client.call<'/api/items/{item_id}', 'delete'>>
    expectTypeOf<DeleteCall>().resolves.toBeVoid()
    // A 204 documented beside a JSON 200 makes the reply a union, not just the body.
    type MaybeCall = ReturnType<typeof client.call<'/api/maybe', 'post'>>
    expectTypeOf<MaybeCall>().resolves.toEqualTypeOf<Item | void>()
    // Compile-time only: these are never run, and each line must stay a type error.
    const never = (): void => {
      // @ts-expect-error the generated contract requires `query.tags`; it may not be omitted
      void client.call('get', '/api/search')
      // @ts-expect-error `query` is present but its required `tags` is missing
      void client.call('get', '/api/search', { query: { limit: 1 } })
      // an all-optional query stays optional
      void client.call('get', '/api/items')
      // a 204 beside a text/csv 200 is readable by `call` (the 204)
      void client.call('get', '/api/maybe')
      // @ts-expect-error not a documented path
      void client.call('get', '/api/nope')
      // @ts-expect-error the path offers no DELETE
      void client.call('delete', '/api/items')
      // @ts-expect-error the body must be { name: string }
      void client.call('post', '/api/items', { body: { title: 'x' } })
      // @ts-expect-error the required body is missing
      void client.call('post', '/api/items')
      // @ts-expect-error a CSV reply is not JSON: callRaw only
      void client.call('get', '/api/items/{item_id}/export', { path: { item_id: '7' } })
      // @ts-expect-error the required path params are missing
      void client.call('get', '/api/items/{item_id}')
      // @ts-expect-error an unbound client (no contract) offers no typed path
      void new (class extends ApiClientBase { protected resolveBaseUrl() { return '' } protected getAuthToken() { return null } protected isAuthEndpoint() { return false } protected handleUnauthorized() {} })().call('get', '/api/items')
    }
    expect(typeof never).toBe('function')
  })
})

// The two apps' bases, mimicked without importing either app (their clients load app-only modules).
class PrefixedBaseClient extends TypedClient {
  constructor(private readonly base: string) {
    super()
  }
  protected resolveBaseUrl() { return this.base }
  /** The SLM shape: the base already ends in /api (or /slm/api), so the key's /api is dropped. */
  protected contractPath(path: string) { return path.replace(/^\/api(?=\/)/, '') }
}

describe('ApiClientBase.contractPath: the final request URL (#12363)', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  beforeEach(() => {
    fetchMock = vi.fn().mockImplementation(async () => json({ id: '1', name: 'n' }))
    vi.stubGlobal('fetch', fetchMock)
  })
  afterEach(() => vi.unstubAllGlobals())

  it('an origin-only base (the main app) keeps the key as is', async () => {
    await new TypedClient().call('get', '/api/items/{item_id}', { path: { item_id: '1' } })
    expect(fetchMock.mock.calls[0][0]).toBe('http://base/api/items/1')
  })

  it.each([['/api', '/api/items/1'], ['/slm/api', '/slm/api/items/1']])('a base ending in %s (the SLM) strips the key prefix once', async (base, url) => {
    const client = new PrefixedBaseClient(base)
    await client.call('get', '/api/items/{item_id}', { path: { item_id: '1' } })
    await client.callRaw('get', '/api/items/{item_id}', { path: { item_id: '1' } })
    expect(fetchMock.mock.calls.map((c) => c[0])).toEqual([url, url])
  })

  it('strips only a leading /api segment', async () => {
    const client = new PrefixedBaseClient('/api') as unknown as { callRaw: (m: string, p: string) => Promise<Response> }
    await client.callRaw('get', '/apiary/x')
    expect(fetchMock.mock.calls[0][0]).toBe('/api/apiary/x')
  })
})

describe('ApiClientBase body deadline (#23071)', () => {
  const opened: ReadableStream[] = []
  // Headers arrive, then the body sends a fragment and never closes: the shape that hung callers forever.
  const stalled = (status = 200) => {
    const body = new ReadableStream({ start: (c) => c.enqueue(new TextEncoder().encode('{"bridges":[')) })
    opened.push(body)
    return new Response(body, { status, headers: { 'content-type': 'application/json' } })
  }
  const abortErr = () => Object.assign(new Error('aborted'), { name: 'AbortError' })
  // A transport that honours its signal while the headers are pending, rejecting with its reason as fetch does.
  // An already-aborted signal rejects at once, as fetch does.
  const pendingHeaders = (_u: string, init: RequestInit) =>
    new Promise<Response>((_r, reject) => {
      const signal = init.signal!
      const fail = () => reject(signal.reason ?? abortErr())
      if (signal.aborted) fail()
      else signal.addEventListener('abort', fail)
    })
  let fetchMock: ReturnType<typeof vi.fn>
  beforeEach(() => {
    vi.useFakeTimers()
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
  })
  // The synthetic streams are not wired to the signal, so "cancels the transport" asserts the fetch signal aborted
  // (what real fetch cancels on) rather than a stream cancel; leftover streams are closed here.
  afterEach(async () => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    await Promise.all(opened.splice(0).map((body) => (body.locked ? undefined : body.cancel())))
  })

  /** The settled outcome of `run` once `ms` of fake time has passed. */
  const after = async <T>(ms: number, run: () => Promise<T>) => {
    const outcome = run().then((value) => ({ value }), (error: unknown) => ({ error }))
    await vi.advanceTimersByTimeAsync(ms)
    return outcome
  }

  it('a GET whose body never completes rejects with RequestTimeoutError, and cancels the transport', async () => {
    fetchMock.mockImplementation(async () => stalled())
    const { error } = (await after(5, () => new TestClient().get('/x', { timeout: 5, maxRetries: 1 }))) as { error: unknown }
    expect(error).toBeInstanceOf(RequestTimeoutError)
    expect((error as RequestTimeoutError).timeoutMs).toBe(5)
    expect((fetchMock.mock.calls[0][1] as RequestInit).signal!.aborted).toBe(true)
  })

  it('a POST whose body never completes rejects with RequestTimeoutError', async () => {
    fetchMock.mockImplementation(async () => stalled())
    const { error } = (await after(5, () => new TestClient().post('/x', { a: 1 }, { timeout: 5 }))) as { error: unknown }
    expect(error).toBeInstanceOf(RequestTimeoutError)
  })

  it('an error status whose body never completes rejects with RequestTimeoutError, not a hang', async () => {
    fetchMock.mockImplementation(async () => stalled(500))
    const { error } = (await after(5, () => new TestClient().get('/x', { timeout: 5, maxRetries: 1 }))) as { error: unknown }
    expect(error).toBeInstanceOf(RequestTimeoutError)
  })

  it('a caller abort during the body read is the AbortError, and is not retried (#23455)', async () => {
    fetchMock.mockImplementation(async () => stalled())
    const controller = new AbortController()
    const pending = new TestClient().get('/x', { signal: controller.signal, maxRetries: 3 }).catch((e: unknown) => e)
    await vi.advanceTimersByTimeAsync(0)
    controller.abort()
    const error = await pending
    expect(error).not.toBeInstanceOf(RequestTimeoutError)
    expect((error as Error).name).toBe('AbortError')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('a caller abort with its own reason is still the AbortError, never that reason', async () => {
    fetchMock.mockImplementation(pendingHeaders)
    const controller = new AbortController()
    const pending = new TestClient().rawRequest('/x', { signal: controller.signal }).catch((e: unknown) => e)
    controller.abort('unmounted')
    const error = await pending
    expect(error).not.toBe('unmounted')
    expect((error as Error).name).toBe('AbortError')
  })

  it('an override that rebuilds the options (dropping the deadline marker) still yields RequestTimeoutError', async () => {
    class Dropping extends TestClient {
      async rawRequest(endpoint: string, options: Parameters<TestClient['rawRequest']>[1] = {}) {
        const { method, body, headers, params, signal, timeout } = options
        return super.rawRequest(endpoint, { method, body, headers, params, signal, timeout })
      }
    }
    fetchMock.mockImplementation(pendingHeaders)
    const { error } = (await after(5, () => new Dropping().get('/x', { timeout: 5, maxRetries: 1 }))) as { error: unknown }
    expect(error).toBeInstanceOf(RequestTimeoutError)
  })

  it('a body timeout is retried with a fresh deadline', async () => {
    fetchMock.mockImplementationOnce(async () => stalled()).mockImplementation(async () => json({ ok: 1 }))
    const outcome = await after(60_000, () => new TestClient().get('/x', { timeout: 5, maxRetries: 2 }))
    expect(outcome).toEqual({ value: { ok: 1 } })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('clears the deadline after a successful body read: no timer is left behind', async () => {
    fetchMock.mockImplementation(async () => json({ ok: 1 }))
    await expect(new TestClient().get('/x')).resolves.toEqual({ ok: 1 })
    await expect(new TestClient().post('/x', {})).resolves.toEqual({ ok: 1 })
    expect(vi.getTimerCount()).toBe(0)
  })

  it('rawRequest keeps its streaming contract: the deadline ends at the headers, the caller owns the body', async () => {
    fetchMock.mockImplementation(async () => stalled())
    const response = await new TestClient().rawRequest('/x', { timeout: 5 })
    expect(vi.getTimerCount()).toBe(0)
    await vi.advanceTimersByTimeAsync(50)
    expect(response.bodyUsed).toBe(false)
    expect((fetchMock.mock.calls[0][1] as RequestInit).signal!.aborted).toBe(false)
  })

  it('every verb funnels through rawRequest, and an override sees a headers timeout as RequestTimeoutError', async () => {
    const seen: string[] = []
    const thrown: unknown[] = []
    class Funnel extends TestClient {
      async rawRequest(endpoint: string, options: Parameters<TestClient['rawRequest']>[1] = {}) {
        seen.push(`${options.method ?? 'GET'} ${endpoint}`)
        return super.rawRequest(endpoint, options).catch((error: unknown) => {
          thrown.push(error)
          throw error
        })
      }
    }
    fetchMock.mockImplementation(async () => json({ ok: 1 }))
    const client = new Funnel()
    await client.get('/a')
    await client.post('/b', {})
    await client.put('/c', {})
    await client.patch('/d', {})
    await client.delete('/e')
    expect(seen).toEqual(['GET /a', 'POST /b', 'PUT /c', 'PATCH /d', 'DELETE /e'])
    fetchMock.mockImplementation(pendingHeaders)
    const { error } = (await after(5, () => client.get('/f', { timeout: 5, maxRetries: 1 }))) as { error: unknown }
    expect(error).toBeInstanceOf(RequestTimeoutError)
    expect(thrown).toHaveLength(1)
    expect(thrown[0]).toBeInstanceOf(RequestTimeoutError)
  })
})
