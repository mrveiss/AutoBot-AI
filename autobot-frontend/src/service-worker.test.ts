// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The service worker the app registers, public/service-worker.js, run in a fake
 * worker scope (#4015, #4041, #24445). The file is served as it is, so the test
 * evaluates that file and drives its event listeners.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { runInNewContext } from 'node:vm'
import { describe, it, expect, vi, beforeEach } from 'vitest'

const read = (path: string) => readFileSync(resolve(__dirname, '..', path), 'utf-8')
const ORIGIN = 'https://app.example'
const DAY = 24 * 60 * 60 * 1000
const MINUTE = 60 * 1000

type Key = string | { url: string }
// A real cache resolves a relative URL against the worker's origin.
const keyOf = (key: Key) => new URL(typeof key === 'string' ? key : key.url, ORIGIN).href

class FakeCache {
  entries = new Map<string, Response>()
  added: string[] = []
  addAll = async (urls: string[]) => {
    this.added.push(...urls)
    for (const url of urls) this.entries.set(keyOf(url), new Response(url))
  }
  match = async (key: Key) => this.entries.get(keyOf(key))?.clone()
  put = async (key: Key, response: Response) => {
    this.entries.set(keyOf(key), response)
  }
  delete = async (key: Key) => this.entries.delete(keyOf(key))
  keys = async () => [...this.entries.keys()].map((url) => ({ url }))
}

class FakeCaches {
  store = new Map<string, FakeCache>()
  cache(name: string) {
    if (!this.store.has(name)) this.store.set(name, new FakeCache())
    return this.store.get(name)!
  }
  open = async (name: string) => this.cache(name)
  keys = async () => [...this.store.keys()]
  delete = async (name: string) => this.store.delete(name)
  match = async (key: Key) => {
    for (const cache of this.store.values()) {
      const hit = await cache.match(key)
      if (hit) return hit
    }
    return undefined
  }
}

type Handler = (event: Record<string, unknown>) => void
const settle = () => new Promise((done) => setTimeout(done, 0))

function startWorker() {
  const handlers = new Map<string, Handler>()
  const caches = new FakeCaches()
  const network = vi.fn<(request: { url: string }) => Promise<Response>>()
  network.mockImplementation(async () => new Response('from network'))
  const self = {
    addEventListener: (type: string, handler: Handler) => handlers.set(type, handler),
    skipWaiting: vi.fn(),
    clients: { claim: vi.fn() },
    location: { origin: ORIGIN },
    registration: { showNotification: vi.fn() },
  }
  const context = { self, caches, fetch: network, Response, Headers, URL, Date, console: { log: () => {}, warn: () => {} } }
  runInNewContext(read('public/service-worker.js'), context)

  /** Dispatch one event and wait for what the worker handed to it. */
  async function dispatch(type: string, extra: Record<string, unknown> = {}) {
    const pending: Promise<unknown>[] = []
    let answer: Promise<Response> | undefined
    handlers.get(type)!({
      waitUntil: (work: Promise<unknown>) => pending.push(work),
      respondWith: (response: Promise<Response>) => {
        answer = Promise.resolve(response)
      },
      ...extra,
    })
    await Promise.all(pending)
    const response = await answer
    await settle()
    return response
  }

  const request = (path: string, init: { method?: string; mode?: string } = {}) =>
    dispatch('fetch', { request: { url: `${ORIGIN}${path}`, method: 'GET', mode: 'cors', ...init } })

  const seed = (cacheName: string, path: string, body: string, age: number) =>
    caches.cache(cacheName).put(`${ORIGIN}${path}`, new Response(body, { headers: { 'X-Cache-Time': `${Date.now() - age}` } }))

  const cached = (cacheName: string, path: string) => caches.cache(cacheName).entries.get(`${ORIGIN}${path}`)

  return { self, caches, network, dispatch, request, seed, cached }
}

const offline = () => Promise.reject(new Error('offline'))

let worker: ReturnType<typeof startWorker>
beforeEach(() => {
  worker = startWorker()
})

describe('Service Worker - install and activate', () => {
  it('precaches the shell and the offline page, and activates at once', async () => {
    await worker.dispatch('install')
    expect(worker.caches.cache('autobot-static-v1').added).toEqual([
      '/',
      '/index.html',
      '/manifest.json',
      '/favicon.ico',
      '/offline.html',
    ])
    expect(worker.self.skipWaiting).toHaveBeenCalled()
  })

  it('drops caches of other versions and keeps its own three', async () => {
    for (const name of ['autobot-static-v0', 'autobot-static-v1', 'autobot-api-v1', 'autobot-analytics-v1']) {
      worker.caches.cache(name)
    }
    await worker.dispatch('activate')

    expect([...worker.caches.store.keys()].sort()).toEqual([
      'autobot-analytics-v1',
      'autobot-api-v1',
      'autobot-static-v1',
    ])
    expect(worker.self.clients.claim).toHaveBeenCalled()
  })

  it.each([
    ['autobot-static-v1', DAY],
    ['autobot-analytics-v1', 5 * MINUTE],
    ['autobot-api-v1', 2 * MINUTE],
  ])('removes from %s only what is older than its expiry', async (cacheName, maxAge) => {
    await worker.seed(cacheName, '/young', 'young', maxAge - 30 * 1000)
    await worker.seed(cacheName, '/old', 'old', maxAge + 30 * 1000)
    await worker.dispatch('activate')

    expect(worker.cached(cacheName, '/young')).toBeDefined()
    expect(worker.cached(cacheName, '/old')).toBeUndefined()
  })
})

describe('Service Worker - start files and offline', () => {
  const START_FILES = ['/', '/index.html', '/manifest.json', '/favicon.ico', '/offline.html']

  it('still holds every start file after install and activate (#24492)', async () => {
    await worker.dispatch('install')
    await worker.dispatch('activate')

    for (const path of START_FILES) expect(worker.cached('autobot-static-v1', path), path).toBeDefined()
  })

  it('serves a page, the app shell and the icon without a network after install and activate', async () => {
    await worker.dispatch('install')
    await worker.dispatch('activate')
    worker.network.mockImplementation(offline)

    const page = await worker.request('/knowledge', { mode: 'navigate' })
    expect(await page!.text()).toBe('/offline.html')
    expect(await (await worker.request('/', { mode: 'navigate' }))!.text()).toBe('/')
    // A static file with no time mark is fetched again first; offline the stored copy answers, every time.
    expect(await (await worker.request('/favicon.ico'))!.text()).toBe('/favicon.ico')
    expect(await (await worker.request('/favicon.ico'))!.text()).toBe('/favicon.ico')
  })

  it('answers 503 for a page when the precache never succeeded', async () => {
    worker.network.mockImplementation(offline)
    expect((await worker.request('/knowledge', { mode: 'navigate' }))!.status).toBe(503)
  })

  it('keeps an expired static file to serve while the network is away', async () => {
    await worker.seed('autobot-static-v1', '/app.js', 'stale', DAY + MINUTE)
    worker.network.mockImplementation(offline)
    expect(await (await worker.request('/app.js'))!.text()).toBe('stale')
  })
})

describe('Service Worker - requests it does not cache', () => {
  it('leaves requests other than GET to the browser', async () => {
    expect(await worker.request('/api/knowledge/search', { method: 'POST' })).toBeUndefined()
    expect(worker.network).not.toHaveBeenCalled()
  })

  it.each(['/api/auth/login', '/api/events/stream', '/api/sessions/123/sync', '/api/ws/live'])(
    'goes to the network for %s and stores nothing',
    async (path) => {
      const response = await worker.request(path)
      expect(await response!.text()).toBe('from network')
      expect(await worker.caches.match(`${ORIGIN}${path}`)).toBeUndefined()
    },
  )

  it('answers 503, or the offline page for a navigation, when such a request fails', async () => {
    await worker.dispatch('install')
    worker.network.mockImplementation(offline)

    expect((await worker.request('/api/auth/me'))!.status).toBe(503)
    const page = await worker.request('/api/auth/sso', { mode: 'navigate' })
    expect(await page!.text()).toBe('/offline.html')
  })
})

describe('Service Worker - cache-first static assets', () => {
  it.each([
    '/js/app.js',
    '/assets/chunk-abc123.js?v=1',
    '/css/style.css',
    '/logo.png',
    '/images/icon.webp',
    '/favicon.ico',
    '/photo.jpg',
    '/photo.jpeg',
    '/anim.gif',
    '/icons.svg',
    '/fonts/inter.woff2',
    '/f/a.woff',
    '/f/fa-brands.ttf',
    '/f/a.eot',
    '/assets/readme',
  ])('stores %s in the static cache', async (path) => {
    await worker.request(path)
    expect(worker.cached('autobot-static-v1', path)).toBeDefined()
    expect(worker.cached('autobot-api-v1', path)).toBeUndefined()
  })

  it('answers from the cache without the network for 24 hours, then fetches again', async () => {
    await worker.seed('autobot-static-v1', '/app.js', 'cached', DAY - MINUTE)
    expect(await (await worker.request('/app.js'))!.text()).toBe('cached')
    expect(worker.network).not.toHaveBeenCalled()

    await worker.seed('autobot-static-v1', '/app.js', 'stale', DAY + MINUTE)
    expect(await (await worker.request('/app.js'))!.text()).toBe('from network')
  })
})

describe('Service Worker - analytics, stale while revalidate', () => {
  it.each(['/api/analytics/summary', '/api/metrics/now', '/api/reports/1'])(
    'answers %s from a fresh cache and refreshes it behind',
    async (path) => {
      await worker.seed('autobot-analytics-v1', path, 'cached', MINUTE)
      expect(await (await worker.request(path))!.text()).toBe('cached')
      expect(await worker.cached('autobot-analytics-v1', path)!.clone().text()).toBe('from network')
    },
  )

  it('waits for the network after 5 minutes, and falls back to the old answer offline', async () => {
    await worker.seed('autobot-analytics-v1', '/api/metrics/now', 'stale', 6 * MINUTE)
    expect(await (await worker.request('/api/metrics/now'))!.text()).toBe('from network')

    await worker.seed('autobot-analytics-v1', '/api/metrics/now', 'stale', 6 * MINUTE)
    worker.network.mockImplementation(offline)
    expect(await (await worker.request('/api/metrics/now'))!.text()).toBe('stale')
  })
})

describe('Service Worker - network-first API calls', () => {
  it.each(['/api/knowledge/search', '/api/templates/list', '/api/config/get'])(
    'asks the network for %s and stores the answer',
    async (path) => {
      await worker.seed('autobot-api-v1', path, 'cached', 0)
      expect(await (await worker.request(path))!.text()).toBe('from network')
      expect(await worker.cached('autobot-api-v1', path)!.clone().text()).toBe('from network')
    },
  )

  it('does not store an answer that is not 200', async () => {
    worker.network.mockImplementation(async () => new Response('no', { status: 500 }))
    expect((await worker.request('/api/config/get'))!.status).toBe(500)
    expect(worker.cached('autobot-api-v1', '/api/config/get')).toBeUndefined()
  })

  it('falls back to the cached answer when the network fails', async () => {
    await worker.seed('autobot-api-v1', '/api/knowledge/list', 'cached', 10 * MINUTE)
    worker.network.mockImplementation(offline)
    expect(await (await worker.request('/api/knowledge/list'))!.text()).toBe('cached')
  })

  it('answers with an offline body, or the offline page for a navigation, with nothing cached', async () => {
    await worker.dispatch('install')
    worker.network.mockImplementation(offline)

    const response = await worker.request('/api/knowledge/list')
    expect(response!.status).toBe(503)
    expect(await response!.json()).toEqual({ error: 'offline', message: 'Service temporarily unavailable' })
    const page = await worker.request('/knowledge', { mode: 'navigate' })
    expect(await page!.text()).toBe('/offline.html')
  })
})

describe('Service Worker - messages from the page', () => {
  it('activates on SKIP_WAITING', async () => {
    await worker.dispatch('message', { data: { type: 'SKIP_WAITING' } })
    expect(worker.self.skipWaiting).toHaveBeenCalled()
  })

  it('deletes every cache on CLEAR_CACHES', async () => {
    worker.caches.cache('autobot-static-v1')
    worker.caches.cache('something-else')
    await worker.dispatch('message', { data: { type: 'CLEAR_CACHES' } })
    expect(worker.caches.store.size).toBe(0)
  })

  it('removes expired entries on CLEANUP_EXPIRED and replies CLEANUP_COMPLETE', async () => {
    await worker.seed('autobot-api-v1', '/old', 'old', 3 * MINUTE)
    const port = { postMessage: vi.fn() }
    await worker.dispatch('message', { data: { type: 'CLEANUP_EXPIRED' }, ports: [port] })

    expect(worker.cached('autobot-api-v1', '/old')).toBeUndefined()
    expect(port.postMessage.mock.calls[0][0]).toEqual({ type: 'CLEANUP_COMPLETE' })
  })
})

// Source checks: main.ts starts the whole app when imported, so it is read, not run.
describe('Service Worker - registration and manifest', () => {
  const main = read('src/main.ts')

  it('registers /service-worker.js for the whole origin on load, busting the cache outside dev', () => {
    expect(main).toMatch(/window\.addEventListener\('load'/)
    expect(main).toMatch(
      /serviceWorker\.register\(\s*'\/service-worker\.js' \+ \(import\.meta\.env\.DEV \? '' : `\?v=\$\{Date\.now\(\)\}`\),\s*\{ scope: '\/' \}/,
    )
  })

  it('checks for a new worker every 60 seconds', () => {
    expect(main).toMatch(/registration\.update\(\)[\s\S]{0,120}\}, 60000\)/)
  })

  it('links a standalone manifest scoped to the root, and ships the offline page', () => {
    expect(read('index.html')).toContain('<link rel="manifest" href="/manifest.json" />')
    expect(JSON.parse(read('public/manifest.json'))).toMatchObject({ display: 'standalone', scope: '/' })
    expect(read('public/offline.html')).toContain('<!DOCTYPE html>')
  })
})
