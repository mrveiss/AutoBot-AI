// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useFleetMetrics — metrics transport behaviour (#13140).
 *
 * This composable is the largest of the `getSlmApiBase()` group (9 call sites)
 * and the one with the most to lose from a mechanical swap, because every read
 * in it is issued from a 30s polling loop. What is asserted here is what the
 * raw `fetch` sites did NOT do:
 *
 *   * the request carried NO `Authorization` header for any token that landed
 *     in storage AFTER the auth store was constructed. `getHeaders()` read
 *     `authStore.token`, and that ref is seeded from storage exactly once
 *     (`stores/auth.ts:66`) — so a login in another tab, or a refresh done
 *     through a different store instance, left the poll going out anonymous
 *     against a session that was demonstrably present;
 *   * no request had a timeout, so a hung SLM backend pinned a poll tick open
 *     indefinitely;
 *
 * and what must NOT change now that the client is in the path:
 *
 *   * a polled read stays single-shot — `slmApiClient.get()` otherwise retries
 *     a 5xx three times with ~3s of exponential backoff, which inside a poll
 *     loop stacks ticks on top of each other;
 *   * `/performance/metrics/prometheus` is still read as TEXT, not parsed as
 *     JSON — it returns the Prometheus exposition format.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent } from 'vue'
import { mount } from '@vue/test-utils'
import { POLL_CONSECUTIVE_ERROR_LIMIT } from '@/constants/api-timeouts'
import { useFleetMetrics } from './useFleetMetrics'
import { useAuthStore } from '@/stores/auth'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const TOKEN_KEY = 'slm_access_token'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function textResponse(body: string, status = 200): Response {
  return new Response(body, { status, headers: { 'content-type': 'text/plain' } })
}

/** The composable is used outside a component here, so lifecycle hooks no-op. */
function metrics() {
  return useFleetMetrics({ autoFetch: false, pollInterval: 0 })
}

function lastInit(mock: ReturnType<typeof vi.fn>): RequestInit {
  return mock.mock.calls[mock.mock.calls.length - 1][1] as RequestInit
}

function headerOf(init: RequestInit, name: string): string | undefined {
  return (init.headers as Record<string, string>)[name]
}

describe('useFleetMetrics transport', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  let originalLocation: Location

  beforeEach(() => {
    sessionStorage.clear()
    localStorage.clear()
    setActivePinia(createPinia())
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    originalLocation = window.location
    Object.defineProperty(window, 'location', {
      configurable: true,
      writable: true,
      value: { pathname: '/monitoring', href: '' } as unknown as Location,
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    Object.defineProperty(window, 'location', {
      configurable: true,
      writable: true,
      value: originalLocation,
    })
  })

  it('sends a bearer that reached storage after the auth store was constructed', async () => {
    // Construct the store with NO session, then write the token — the shape of
    // a login in another tab, or of a refresh performed through a different
    // store instance. `authStore.token` is seeded from storage once, at
    // construction, so it is still null here and `getHeaders()` produced no
    // Authorization header at all: the poll went out anonymous against a
    // session that plainly exists. The client re-reads storage per request.
    useAuthStore()
    sessionStorage.setItem(TOKEN_KEY, 'poll-token')
    fetchMock.mockResolvedValue(jsonResponse({ fleet_metrics: {}, health_summary: {} }))

    await metrics().fetchDashboard()

    expect(headerOf(lastInit(fetchMock), 'Authorization')).toBe('Bearer poll-token')
  })

  it('gives every polled read an abort signal, so a hung backend cannot pin a tick open', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'poll-token')
    fetchMock.mockResolvedValue(jsonResponse({ fleet_metrics: {}, health_summary: {} }))

    await metrics().fetchDashboard()

    expect(lastInit(fetchMock).signal).toBeInstanceOf(AbortSignal)
  })

  it('keeps a polled read single-shot on a 500 rather than retrying inside the tick', async () => {
    // Regression guard on POLL_OPTS, not a pre-change defect: the raw fetch
    // did not retry either. Dropping `maxRetries` would silently turn one
    // 30s tick into three attempts with ~3s of backoff.
    sessionStorage.setItem(TOKEN_KEY, 'poll-token')
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'boom' }, 500))

    const m = metrics()
    await m.fetchFleetMetrics()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(m.error.value).toContain('500')
  })

  it('reports a failed dashboard read instead of leaving the panel silently stale', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'poll-token')
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'dashboard down' }, 503))

    const m = metrics()
    await m.fetchDashboard()

    expect(m.isConnected.value).toBe(false)
    expect(m.error.value).toContain('dashboard down')
  })

  it('resolves endpoints against the SLM API base', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'poll-token')
    fetchMock.mockResolvedValue(jsonResponse({ nodes: [] }))

    await metrics().fetchNPUDetails()

    expect(fetchMock.mock.calls[0][0]).toBe('/api/npu/nodes')
  })

  it('reads the Prometheus export as text, not as JSON', async () => {
    // `get()` would call response.json() and reject on the exposition format —
    // this read keeps the Response object on purpose.
    sessionStorage.setItem(TOKEN_KEY, 'poll-token')
    const exposition = '# HELP slm_up\nslm_up 1\n'
    fetchMock.mockResolvedValue(textResponse(exposition))

    const m = metrics()
    await m.fetchPrometheusExport()

    expect(fetchMock.mock.calls[0][0]).toBe('/api/performance/metrics/prometheus')
    expect(m.prometheusExport.value).toBe(exposition)
    expect(m.error.value).toBeNull()
  })

  it('clears the session and redirects when a poll is rejected as unauthorised', async () => {
    // The raw sites dropped a 401: `if (response.ok)` with no else left the
    // panel rendering stale numbers against a dead session.
    sessionStorage.setItem(TOKEN_KEY, 'expired-token')
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'Not authenticated' }, 401))

    await metrics().fetchAlerts()

    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    // #18892: the base-aware login URL carries the current route back as ?redirect=
    expect(window.location.href).toBe('/login?redirect=%2Fmonitoring')
  })
})

describe('useFleetMetrics GPU state and recommendations (#15226)', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  const measured = {
    device_type: 'nvidia-gpu',
    index: 0,
    name: 'NVIDIA GeForce RTX 4070 Laptop GPU',
    monitored: true,
    utilization_percent: 12,
    memory_used_mb: 2048,
    memory_total_mb: 8192,
    temperature_celsius: 51,
    power_watts: 2,
  }
  const nodeStatus = (state: string, devices: unknown[] = []) => ({
    node_id: 'n1',
    hostname: 'worker-1',
    node_status: 'online',
    state,
    devices,
    last_heartbeat: null,
  })

  beforeEach(() => {
    setActivePinia(createPinia())
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('reads each node\'s GPUs from the SLM and summarises the measured ones', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ nodes: [nodeStatus('present', [measured])], total: 1 }))
    const metrics = useFleetMetrics({ autoFetch: false })

    await metrics.fetchGPUDetails()

    expect(fetchMock.mock.calls[0][0]).toBe('/api/monitoring/gpu/nodes')
    expect(metrics.gpuNodes.value).toHaveLength(1)
    expect(metrics.gpuDetails.value).toMatchObject({ available: true, utilization_percent: 12, memory_utilization_percent: 25 })
    expect(metrics.gpuUnavailable.value).toBe(false)
  })

  it('leaves the fleet summary empty, not zeroed, when no GPU is measured', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ nodes: [nodeStatus('none'), nodeStatus('present', [{ ...measured, monitored: false }])], total: 2 }),
    )
    const metrics = useFleetMetrics({ autoFetch: false })

    await metrics.fetchGPUDetails()

    expect(metrics.gpuDetails.value).toBeNull()
    expect(metrics.gpuNodes.value).toHaveLength(2)
  })

  it('marks the GPU read unavailable when the SLM does not answer', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: 'boom' }, 500))
    const metrics = useFleetMetrics({ autoFetch: false })

    await metrics.fetchGPUDetails()

    expect(metrics.gpuUnavailable.value).toBe(true)
    expect(metrics.gpuDetails.value).toBeNull()
  })

  const noFigures = { utilization_percent: null, acceleration_ratio: null, inference_count: null }

  it.each([
    ['a worker with an NPU', [{ capabilities: { npuAvailable: true } }, { capabilities: null }], true],
    ['only workers without one', [{ capabilities: { npuAvailable: false } }], false],
    ['a worker without one and one that did not tell', [{ capabilities: { npuAvailable: false } }, { capabilities: { npuAvailable: null } }], null],
    ['no worker detected yet', [{ capabilities: null }], null],
    ['no node with an NPU worker', [], false],
  ])('reports no NPU figure the route does not give: %s', async (_case, nodes, available) => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ nodes, total: nodes.length }))
    const metrics = useFleetMetrics({ autoFetch: false })

    await metrics.fetchNPUDetails()

    expect(metrics.npuDetails.value).toEqual({ available, ...noFigures })
  })

  it('tells a failed NPU read from a fleet without an NPU', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: 'boom' }, 500))
    const metrics = useFleetMetrics({ autoFetch: false })

    await metrics.fetchNPUDetails()

    expect(metrics.npuDetails.value).toEqual({ available: null, ...noFigures })
    expect(metrics.npuUsage.value).toBeNull()
  })

  it('reports recommendations as unavailable rather than as an empty list', async () => {
    const metrics = useFleetMetrics({ autoFetch: false })

    await metrics.fetchRecommendations()

    expect(metrics.recommendations.value).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('useFleetMetrics shared dashboard poller (#19482)', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  const OK = { fleet_metrics: {}, health_summary: {} }

  beforeEach(() => {
    vi.useFakeTimers()
    sessionStorage.clear()
    localStorage.clear()
    setActivePinia(createPinia())
    fetchMock = vi.fn(async () => jsonResponse(OK))
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('reads on start() without waiting a full interval', async () => {
    const { poller } = useFleetMetrics({ autoFetch: false, pollInterval: 1000 })

    poller.start('')
    await vi.advanceTimersByTimeAsync(0)

    expect(fetchMock).toHaveBeenCalled()
    expect(poller.isPolling.value).toBe(true)
    poller.stop()
  })

  it('pauses after the consecutive error limit and Retry restarts it', async () => {
    fetchMock.mockImplementation(async () => jsonResponse({ detail: 'down' }, 500))
    const { poller } = useFleetMetrics({ autoFetch: false, pollInterval: 1000 })

    poller.start('')
    await vi.advanceTimersByTimeAsync(1000 * POLL_CONSECUTIVE_ERROR_LIMIT)
    expect(poller.pausedOnErrors.value).toBe(true)
    expect(poller.isPolling.value).toBe(false)

    fetchMock.mockImplementation(async () => jsonResponse(OK))
    poller.start('')
    await vi.advanceTimersByTimeAsync(0)
    expect(poller.pausedOnErrors.value).toBe(false)
    expect(poller.isPolling.value).toBe(true)
    poller.stop()
  })

  it('does not poll behind the back of a caller that set autoFetch off', async () => {
    const Off = defineComponent({
      setup() {
        useFleetMetrics({ autoFetch: false, pollInterval: 1000 })
        return () => null
      },
    })
    const wrapper = mount(Off)

    await vi.advanceTimersByTimeAsync(5000)

    expect(fetchMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
