// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #15224 — a failed per-service action must reach the operator.
 *
 * `POST /orchestration/services/:name/{start,stop,restart}` answers HTTP 200
 * with `success: false` when the action fails — `api/orchestration.py` returns
 * `success=success` rather than an error status. The deleted ServicesView.vue
 * set `errorMessage` on exactly that branch. When the per-node tab took over,
 * the three per-service actions set `error` only from `catch`, which a 200
 * never enters, so the operator clicked the button, the action failed, and
 * nothing appeared anywhere in the UI.
 *
 * `restartAllNodeServices` was given this branch during the #15224 review and
 * is already pinned in `useOrchestrationManagement.statusUpdate.test.ts`
 * ("sets orchestration.error on an HTTP 200 partial failure"). Its three
 * siblings were missed. This file covers those, so the set is complete rather
 * than one-in-four.
 *
 * Asserted on `error` rather than on a logger call: the red banner
 * (`OrchestrationView.vue`, `v-if="orchestration.error"`) is what an operator
 * actually sees, and a test satisfied by a log line would pass on the broken
 * version. The composable returns `reactive({...})`, so refs arrive unwrapped.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('@/stores/fleet', () => ({
  useFleetStore: () => ({
    nodes: [],
    setServiceStatus: vi.fn(),
    updateServiceStatus: vi.fn(),
  }),
}))

vi.mock('@/composables/useSlmWebSocket', () => ({
  useSlmWebSocket: () => ({
    connect: vi.fn(),
    subscribeAll: vi.fn(),
    onServiceStatus: vi.fn(),
    connected: { value: false },
  }),
}))

import { useOrchestrationManagement } from './useOrchestrationManagement'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
})

/** The three actions the restart-all fix skipped over. */
const ACTIONS: ReadonlyArray<{
  label: string
  invoke: (o: ReturnType<typeof useOrchestrationManagement>) => Promise<unknown>
}> = [
  { label: 'startService', invoke: (o) => o.startService('autobot-backend', { node_id: 'node-a' }) },
  { label: 'stopService', invoke: (o) => o.stopService('autobot-backend', { node_id: 'node-a' }) },
  { label: 'restartService', invoke: (o) => o.restartService('autobot-backend', { node_id: 'node-a' }) },
]

describe('a 200 carrying success:false is surfaced, not swallowed (#15224)', () => {
  it.each(ACTIONS)('$label sets error from the failure message', async ({ invoke }) => {
    fetchMock.mockResolvedValue(
      jsonResponse({ success: false, message: 'systemd refused: unit is masked' })
    )

    const o = useOrchestrationManagement()
    const result = await invoke(o)

    // The response is still returned — the caller needs it — but the failure
    // must ALSO be visible outside devtools.
    expect((result as { success: boolean } | null)?.success).toBe(false)
    expect(o.error).toBe('systemd refused: unit is masked')
  })

  it.each(ACTIONS)('$label still reports when the failure carries no message', async ({ label, invoke }) => {
    fetchMock.mockResolvedValue(jsonResponse({ success: false }))

    const o = useOrchestrationManagement()
    await invoke(o)

    expect(o.error, `${label} left the operator with no indication of failure`).toBeTruthy()
  })

  it.each(ACTIONS)('$label leaves error clear when the action succeeds', async ({ invoke }) => {
    fetchMock.mockResolvedValue(jsonResponse({ success: true, message: 'started' }))

    const o = useOrchestrationManagement()
    await invoke(o)

    expect(o.error).toBeNull()
  })

  it.each(ACTIONS)('$label still reports a transport failure', async ({ invoke }) => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'node unreachable' }, 502))

    const o = useOrchestrationManagement()
    const result = await invoke(o)

    expect(result).toBeNull()
    expect(o.error).toBe('node unreachable')
  })
})

type Management = ReturnType<typeof useOrchestrationManagement>

/** Answers every request with a fresh body: a bulk action reads the fleet status after it. */
function answer(body: unknown): void {
  fetchMock.mockImplementation(async () => jsonResponse(body))
}

const REFUSED = { success: false, message: 'refused by the server' }
const ALL_FAILED = {
  results: { redis: { success: false } },
  success_count: 0,
  failure_count: 1,
}

const EVERY_ACTION: ReadonlyArray<[string, (o: Management) => Promise<unknown>, unknown, string]> = [
  ['startService', (o) => o.startService('redis'), REFUSED, REFUSED.message],
  ['stopService', (o) => o.stopService('redis'), REFUSED, REFUSED.message],
  ['restartService', (o) => o.restartService('redis'), REFUSED, REFUSED.message],
  [
    'migrateService',
    (o) => o.migrateService('redis', { source_node_id: 'a', target_node_id: 'b' }),
    REFUSED,
    REFUSED.message,
  ],
  ['startFleetService', (o) => o.startFleetService('redis'), REFUSED, REFUSED.message],
  ['stopFleetService', (o) => o.stopFleetService('redis'), REFUSED, REFUSED.message],
  ['restartFleetService', (o) => o.restartFleetService('redis'), REFUSED, REFUSED.message],
  ['startAllServices', (o) => o.startAllServices(), ALL_FAILED, '1 of 1 services failed: redis'],
  ['stopAllServices', (o) => o.stopAllServices(), ALL_FAILED, '1 of 1 services failed: redis'],
  ['restartAllServices', (o) => o.restartAllServices(), ALL_FAILED, '1 of 1 services failed: redis'],
  ['restartAllNodeServices', (o) => o.restartAllNodeServices('node-a'), REFUSED, REFUSED.message],
]

const PARTIAL_BULK = {
  results: { redis: { success: true }, backend: { success: false }, frontend: { success: false } },
  success_count: 1,
  failure_count: 2,
}
const PARTIAL_NODE = {
  success: false,
  message: 'Restarted 1/3 services, 2 failed',
  total_services: 3,
  results: [
    { service_name: 'redis', success: true },
    { service_name: 'backend', success: false },
    { service_name: 'frontend', success: false },
  ],
}
const TWO_OF_THREE = '2 of 3 services failed: backend, frontend'

const PARTIAL: ReadonlyArray<[string, (o: Management) => Promise<unknown>, unknown, string]> = [
  ['startAllServices', (o) => o.startAllServices(), PARTIAL_BULK, TWO_OF_THREE],
  ['stopAllServices', (o) => o.stopAllServices(), PARTIAL_BULK, TWO_OF_THREE],
  ['restartAllServices', (o) => o.restartAllServices(), PARTIAL_BULK, TWO_OF_THREE],
  ['restartAllNodeServices', (o) => o.restartAllNodeServices('node-a'), PARTIAL_NODE, TWO_OF_THREE],
  [
    'restartFleetService',
    (o) => o.restartFleetService('redis'),
    { success: false, message: 'Restarted on 1/2 nodes', diagnostics: { 'node-b': 'unit failed' } },
    'Restarted on 1/2 nodes. Failed on: node-b',
  ],
]

describe('every action reports a refused or partly failed answer the same way (#24526)', () => {
  it.each(EVERY_ACTION)('%s sets error on a refusal', async (_name, invoke, body, expected) => {
    answer(body)
    const o = useOrchestrationManagement()

    await invoke(o)

    expect(o.error).toBe(expected)
  })

  it.each(PARTIAL)('%s says how many failed and which', async (_name, invoke, body, expected) => {
    answer(body)
    const o = useOrchestrationManagement()

    await invoke(o)

    expect(o.error).toBe(expected)
  })

  it('keeps the refusal through a refresh, until the next action or a clear', async () => {
    answer(REFUSED)
    const o = useOrchestrationManagement()
    await o.startService('redis')

    answer({ services: [], total_services: 0 })
    await o.fetchFleetServices()
    expect(o.error).toBe(REFUSED.message)

    o.clearError()
    expect(o.error).toBeNull()
  })
})
