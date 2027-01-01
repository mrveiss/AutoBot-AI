// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The builder's notice socket comes back after a drop, but not after a "no" (#24512).
 * The real useWebSocket runs against the mock WebSocket, so its limits and backoff are the ones measured.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { effectScope, watch, type EffectScope } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
const toast = vi.hoisted(() => vi.fn())

vi.mock('@/utils/ApiClient', () => ({ default: http }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: toast }) }))
vi.mock('@/i18n', () => ({
  default: { global: { t: (key: string, p?: { step?: string }) => (p?.step ? `${key}|${p.step}` : key) } },
}))

import { NOTICES_DOWN_AFTER_MS, STABLE_OPEN_MS, useWorkflowNoticeSocket } from '../workflow/useWorkflowNoticeSocket'
import { useWorkflowBuilder } from '../useWorkflowBuilder'
import { HttpError } from '@autobot/ui'
import { useUserStore } from '@/stores/useUserStore'
import { MockWebSocket } from '../../test/mocks/websocket-mock'

/** The mock opens 10 ms after construction; the first retry waits one second. */
const OPEN_MS = 10
const FIRST_RETRY_MS = 1000
/** Past every backoff delay of the five attempts. */
const PAST_ALL_RETRIES_MS = 120_000

let scope: EffectScope

const latest = () => MockWebSocket.getLatestInstance()!
const sockets = () => MockWebSocket.getAllInstances().length
const advance = (ms: number) => vi.advanceTimersByTimeAsync(ms)

/** The server (or the network) closes the newest socket, whether or not it had opened. */
function drop(code = 1006) {
  latest().cancelPendingOpen()
  latest().simulateClose(code)
}

/** Lets every pending retry run, and fails each before it opens. */
async function failEveryRetry() {
  for (let i = 0; i < 10; i++) {
    await vi.advanceTimersToNextTimerAsync()
    if (latest().readyState === MockWebSocket.CONNECTING) drop()
  }
}

/** Runs the pending timers until the next retry's socket is open, or none is left. */
async function untilOpen() {
  for (let i = 0; i < 20 && latest().readyState !== MockWebSocket.OPEN; i++) await vi.advanceTimersToNextTimerAsync()
}

async function openSocket(reread = vi.fn(async () => true)) {
  const socket = scope.run(() => useWorkflowNoticeSocket({ onFrame: vi.fn(), reread }))!
  socket.connect('session-1')
  await advance(OPEN_MS)
  return { socket, reread }
}

beforeEach(() => {
  vi.useFakeTimers()
  MockWebSocket.mockImplementation()
  MockWebSocket.clearInstances()
  setActivePinia(createPinia())
  useUserStore().authState.token = 'x'.repeat(12)
  scope = effectScope()
  toast.mockReset()
  http.get.mockReset().mockResolvedValue({ workflows: [] })
})

afterEach(() => {
  scope.stop()
  MockWebSocket.restoreImplementation()
  MockWebSocket.clearInstances()
  vi.useRealTimers()
})

describe('reconnect after a drop (#24512)', () => {
  it('opens a new socket and reads once; the first open reads nothing', async () => {
    const { reread } = await openSocket()
    expect(reread).not.toHaveBeenCalled()

    drop()
    await advance(FIRST_RETRY_MS + OPEN_MS)

    expect(sockets()).toBe(2)
    expect(latest().url).toContain('workflow_ws/session-1')
    expect(reread).toHaveBeenCalledTimes(1)
  })

  it('reads once however many attempts the outage took', async () => {
    const { reread } = await openSocket()
    drop()
    await advance(FIRST_RETRY_MS)
    drop()
    await advance(2 * FIRST_RETRY_MS + OPEN_MS)

    expect(sockets()).toBe(3)
    expect(reread).toHaveBeenCalledTimes(1)
  })

  it('tries again after 1013, try again later', async () => {
    await openSocket()
    drop(1013)
    await advance(FIRST_RETRY_MS)
    expect(sockets()).toBe(2)
  })

  it('stops after the shared limit of five attempts', async () => {
    await openSocket()
    drop()
    await failEveryRetry()
    expect(sockets()).toBe(6)
  })

  it('a new session after the retries ran out gets its own retries', async () => {
    const { socket } = await openSocket()
    drop()
    await failEveryRetry()
    socket.connect('session-2')
    const before = sockets()

    drop()
    await advance(FIRST_RETRY_MS)

    expect(sockets()).toBe(before + 1)
  })

  it('gives up, with the warning on, when every new socket is dropped again', async () => {
    const { socket } = await openSocket()
    for (let i = 0; i < 10 && latest().readyState === MockWebSocket.OPEN; i++) {
      drop(1013)
      await untilOpen()
    }
    expect(sockets()).toBe(6)
    expect(socket.noticesDown.value).toBe(true)
  })

  it('gives five attempts again once a socket has held', async () => {
    await openSocket()
    drop()
    await advance(FIRST_RETRY_MS + OPEN_MS + STABLE_OPEN_MS)
    drop()
    await failEveryRetry()
    expect(sockets()).toBe(7)
  })

  it('warns when the read after the reconnect failed', async () => {
    await openSocket(vi.fn(async () => false))
    drop()
    await advance(FIRST_RETRY_MS + OPEN_MS)
    expect(toast).toHaveBeenCalledWith('workflow.views.failedToLoad', 'warning')
  })
})

describe('no retry after a refusal (#24512)', () => {
  it.each([1000, 1008, 4001, 4403])('close code %i ends it', async (code) => {
    await openSocket()
    drop(code)
    await advance(PAST_ALL_RETRIES_MS)
    expect(sockets()).toBe(1)
  })

  it('does not retry without a sign-in', async () => {
    await openSocket()
    useUserStore().authState.token = ''
    drop()
    await advance(PAST_ALL_RETRIES_MS)
    expect(sockets()).toBe(1)
  })

  it('does not retry with an expired sign-in', async () => {
    await openSocket()
    useUserStore().authState.expiresAt = new Date(Date.now() - 1)
    drop()
    await advance(PAST_ALL_RETRIES_MS)
    expect(sockets()).toBe(1)
  })

  it('signing out while a retry waits ends it', async () => {
    await openSocket()
    drop()
    useUserStore().authState.token = ''
    await advance(PAST_ALL_RETRIES_MS)
    expect(sockets()).toBe(1)
  })

  it('leaving the page ends a waiting retry and the notice', async () => {
    const { socket } = await openSocket()
    drop()
    socket.disconnect()
    await advance(PAST_ALL_RETRIES_MS)
    expect(sockets()).toBe(1)
    expect(socket.noticesDown.value).toBe(false)
  })
})

describe('the notices-not-arriving flag (#24512)', () => {
  it('stays off through a drop that the first retry mends', async () => {
    const { socket } = await openSocket()
    const seen: boolean[] = []
    watch(socket.noticesDown, (down) => seen.push(down), { flush: 'sync' })

    drop()
    await advance(NOTICES_DOWN_AFTER_MS * 2)

    expect(seen).toEqual([])
  })

  it('turns on once for a lasting outage and off when the socket is back', async () => {
    const { socket } = await openSocket()
    const seen: boolean[] = []
    watch(socket.noticesDown, (down) => seen.push(down), { flush: 'sync' })

    drop()
    await advance(FIRST_RETRY_MS)
    drop() // second attempt fails
    await advance(2 * FIRST_RETRY_MS)
    drop() // third attempt fails, past the delay
    expect(socket.noticesDown.value).toBe(true)
    await advance(4 * FIRST_RETRY_MS + OPEN_MS)
    expect(seen).toEqual([true]) // open, but not yet held
    await advance(STABLE_OPEN_MS)

    expect(seen).toEqual([true, false])
  })

  it('turns on after a refusal, which nothing will mend', async () => {
    const { socket } = await openSocket()
    drop(1008)
    await advance(NOTICES_DOWN_AFTER_MS)
    expect(socket.noticesDown.value).toBe(true)
  })
})

const waiting = { workflow_id: 'wf-1', steps: [{ step_id: 's1', status: 'waiting_approval' }] }
const urls = (part: string) => http.get.mock.calls.filter((c) => String(c[0]).includes(part)).length

describe('the builder after a reconnect (#24512)', () => {
  it('reads the list once and shows the step that began waiting during the drop', async () => {
    const builder = scope.run(() => useWorkflowBuilder())!
    builder.connectWebSocket('session-1')
    await advance(OPEN_MS)
    http.get.mockImplementation(async (url: string) =>
      url.includes('workflow_status') ? { workflow: waiting } : { workflows: url.includes('completed') ? [] : [waiting] },
    )

    drop()
    await advance(FIRST_RETRY_MS + OPEN_MS)

    expect(urls('active_workflows')).toBe(1)
    expect(builder.stepsAwaitingApproval.value.map((s) => s.step_id)).toEqual(['s1'])
    expect(builder.error.value).toBeNull()
  })

  it('refreshes the displayed workflow too', async () => {
    const builder = scope.run(() => useWorkflowBuilder())!
    builder.connectWebSocket('session-1')
    await advance(OPEN_MS)
    builder.currentWorkflow.value = { workflow_id: 'wf-1', steps: [] } as never
    http.get.mockImplementation(async (url: string) =>
      url.includes('workflow_status') ? { workflow: waiting } : { workflows: [] },
    )

    drop()
    await advance(FIRST_RETRY_MS + OPEN_MS)

    expect(builder.stepsAwaitingApproval.value.map((s) => s.step_id)).toEqual(['s1'])
  })

  it('reads again, and does not publish, a list that a live event overtook', async () => {
    const row = (status: string) => ({ workflow_id: 'wf-1', current_step: 1, steps: [{ step_id: 's1', status }] })
    const builder = scope.run(() => useWorkflowBuilder())!
    builder.activeWorkflows.value = [row('pending')] as never
    let answerStale = (_: unknown) => {}
    http.get
      .mockReset()
      .mockReturnValueOnce(new Promise((resolve) => (answerStale = resolve)))
      .mockResolvedValue({ workflows: [row('completed')] })

    const load = builder.loadActiveWorkflows()
    builder.applyWorkflowProgress({ workflow_id: 'wf-1', step_id: 's1', event_type: 'workflow_step_completed' })
    answerStale({ workflows: [row('pending')] })
    await load

    expect(urls('active_workflows')).toBe(2)
    expect(builder.activeWorkflows.value[0].steps[0].status).toBe('completed')
  })

  it('publishes around the patched row when every read is overtaken', async () => {
    const steps = () => [{ step_id: 's1', status: 'pending' }]
    const row = (workflow_id: string) => ({ workflow_id, current_step: 1, steps: steps() })
    const builder = scope.run(() => useWorkflowBuilder())!
    builder.activeWorkflows.value = [row('wf-1')] as never
    http.get.mockImplementation(async () => {
      builder.applyWorkflowProgress({ workflow_id: 'wf-1', step_id: 's1', event_type: 'workflow_step_completed' })
      return { workflows: [row('wf-1'), row('wf-2')] }
    })

    await builder.loadActiveWorkflows()

    expect(urls('active_workflows')).toBe(3)
    expect(builder.activeWorkflows.value.map((w) => w.steps[0].status)).toEqual(['completed', 'pending'])
  })
})

const held = (workflow_id: string) => ({
  workflow_id,
  steps: [{ step_id: 's1', description: 'Restart', status: 'waiting_approval' }],
})

/** A builder whose socket has just dropped; set the server's answers, then `reconnect()`. */
async function droppedBuilder(shown?: unknown) {
  const builder = scope.run(() => useWorkflowBuilder())!
  builder.connectWebSocket('session-1')
  await advance(OPEN_MS)
  if (shown) builder.currentWorkflow.value = shown as never
  drop()
  return builder
}
const reconnect = () => advance(FIRST_RETRY_MS + OPEN_MS)
const deferred = () => {
  let resolve = (_: unknown) => {}
  const promise = new Promise((r) => (resolve = r))
  return { promise, resolve }
}

describe('the read after a gap (#24512)', () => {
  it('keeps the displayed workflow on a 404, which another backend process may answer, and warns', async () => {
    const builder = await droppedBuilder(held('wf-elsewhere'))
    http.get.mockImplementation(async (url: string) => {
      if (url.includes('workflow_status')) throw new HttpError(404, 'not found')
      return { workflows: url.includes('completed') ? [] : [held('wf-2')] }
    })

    await reconnect()

    expect(builder.currentWorkflow.value?.workflow_id).toBe('wf-elsewhere')
    expect(toast).toHaveBeenCalledWith('workflow.views.failedToLoad', 'warning')
  })

  it.each([
    ['a list without it', []],
    ['a status that answers 404', [held('wf-1')]],
  ])('still restores the waiting workflow after %s', async (_name, firstList) => {
    const builder = scope.run(() => useWorkflowBuilder())!
    let list: unknown[] = firstList
    let found = false
    http.get.mockImplementation(async (url: string) => {
      if (!url.includes('workflow_status')) return { workflows: list }
      if (!found) throw new HttpError(404, 'not found')
      return { workflow: held('wf-1') }
    })
    await builder.loadActiveWorkflows()
    expect(builder.currentWorkflow.value).toBeNull()

    list = [held('wf-1')]
    found = true
    await builder.loadActiveWorkflows()

    expect(builder.currentWorkflow.value?.workflow_id).toBe('wf-1')
  })

  it.each([
    ['the displayed workflow', held('wf-1')],
    ['the waiting workflow', undefined],
  ])('warns when the status of %s cannot be read', async (_name, shown) => {
    await droppedBuilder(shown)
    http.get.mockImplementation(async (url: string) => {
      if (url.includes('workflow_status')) throw new HttpError(500, 'down')
      return { workflows: url.includes('completed') ? [] : [held('wf-1')] }
    })

    await reconnect()

    expect(toast).toHaveBeenCalledWith('workflow.views.failedToLoad', 'warning')
  })

  it('announces each wait elsewhere once, with its workflow, however often the socket drops', async () => {
    const builder = await droppedBuilder({ workflow_id: 'wf-1', steps: [] })
    http.get.mockImplementation(async (url: string) => {
      if (url.includes('workflow_status')) return { workflow: { workflow_id: 'wf-1', steps: [] } }
      const waits = [{ ...held('wf-2'), name: 'Backup' }, { ...held('wf-3'), name: 'Update' }]
      return { workflows: url.includes('completed') ? [] : waits }
    })

    await reconnect()
    await advance(STABLE_OPEN_MS) // the socket held, so the next retry again comes after one second
    drop()
    await reconnect()

    expect(urls('active_workflows')).toBe(2)
    expect(builder.currentWorkflow.value?.workflow_id).toBe('wf-1')
    expect(toast.mock.calls.map((c) => c[0])).toEqual([
      'workflow.builder.stepAwaitingApproval|Backup: Restart',
      'workflow.builder.stepAwaitingApproval|Update: Restart',
    ])
  })

  it('announces at most three waits elsewhere after one reconnect', async () => {
    await droppedBuilder({ workflow_id: 'wf-1', steps: [] })
    const waits = ['wf-2', 'wf-3', 'wf-4', 'wf-5'].map((id) => ({ ...held(id), name: id }))
    http.get.mockImplementation(async (url: string) => {
      if (url.includes('workflow_status')) return { workflow: { workflow_id: 'wf-1', steps: [] } }
      return { workflows: url.includes('completed') ? [] : waits }
    })

    await reconnect()

    expect(toast.mock.calls.map((c) => c[0])).toEqual(
      ['wf-2', 'wf-3', 'wf-4'].map((id) => `workflow.builder.stepAwaitingApproval|${id}: Restart`),
    )
  })

  it('leaves the restore to the list that supersedes its own', async () => {
    const builder = await droppedBuilder()
    const first = deferred()
    const second = deferred()
    const lists = [first.promise, second.promise]
    http.get.mockImplementation(async (url: string) => {
      if (url.includes('workflow_status')) return { workflow: held('wf-1') }
      return url.includes('completed') ? { workflows: [] } : lists.shift()
    })
    await reconnect()

    const newer = builder.loadActiveWorkflows()
    first.resolve({ workflows: [] })
    await advance(0)
    second.resolve({ workflows: [held('wf-1')] })
    await newer

    expect(builder.currentWorkflow.value?.workflow_id).toBe('wf-1')
  })

  it('does not show the previous company\'s workflow after a switch during the read', async () => {
    const builder = await droppedBuilder()
    const status = deferred()
    http.get.mockImplementation(async (url: string) => {
      if (url.includes('workflow_status')) return status.promise
      return { workflows: url.includes('completed') ? [] : [held('wf-1')] }
    })
    await reconnect()
    expect(urls('workflow_status')).toBe(1)

    builder.invalidateCompanyScope()
    status.resolve({ workflow: held('wf-1') })
    await advance(0)

    expect(builder.currentWorkflow.value).toBeNull()
  })
})
