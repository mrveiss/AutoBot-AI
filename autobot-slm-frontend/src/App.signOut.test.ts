// Copyright 2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #21849: a sign-out clears the provisioning run and the fleet list, and an answer or a socket close
 * from before it changes nothing afterwards. Driven through the shell's sign-in watcher.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import i18n from '@/i18n'
import { useAuthStore } from '@/stores/auth'
import { useFleetStore } from '@/stores/fleet'
import { useProvisionStore } from '@/stores/provision'
import App from './App.vue'

const api = vi.hoisted(() => ({
  getNodes: vi.fn(),
  getProvisionStatus: vi.fn(),
  registerNode: vi.fn(),
  renewCertificate: vi.fn(),
  getCertificateStatus: vi.fn(),
}))
const events = vi.hoisted(() => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  subscribeAll: vi.fn(),
  onHealthUpdate: vi.fn(),
  onNodeStatus: vi.fn(),
}))
const blank = vi.hoisted(() => () => ({ default: { render: () => null } }))

vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => api }))
vi.mock('@/composables/useSlmWebSocket', () => ({ useSlmWebSocket: () => events }))
vi.mock('@/composables/useSlmTheme', () => ({ useSlmTheme: () => ({ init: () => {} }) }))
vi.mock('@/composables/useSlmDensity', () => ({ useSlmDensity: () => ({ init: () => {} }) }))
vi.mock('@/composables/useTimezone', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/composables/useTimezone')>()),
  ensureTimezone: () => {},
}))
vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => ({ name: 'login' }),
  useRouter: () => ({ push: () => {} }),
  RouterView: { render: () => null },
}))
vi.mock('@/components/common/Sidebar.vue', blank)
vi.mock('@/components/UpdateNotification.vue', blank)
vi.mock('@/components/FleetIncompleteNotice.vue', blank)
vi.mock('@/components/OptionalStepWarnings.vue', blank)

class FakeSocket {
  static OPEN = 1
  static CONNECTING = 0
  static instances: FakeSocket[] = []
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null

  constructor() {
    FakeSocket.instances.push(this)
  }

  send(): void {}

  close(): void {
    this.readyState = 3
  }
}

const node = (id: string) => ({ node_id: id, hostname: id, status: 'online', roles: [] })

function deferred() {
  let resolve!: (value: unknown) => void
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

async function signedIn() {
  const pinia = createPinia()
  setActivePinia(pinia)
  mount(App, { global: { plugins: [pinia, i18n] } })
  const auth = useAuthStore()
  auth.token = 'session'
  await flushPromises()
  return { auth, fleet: useFleetStore(), provision: useProvisionStore() }
}

/** A run under way: its socket open and one line in the log. */
function running(provision: ReturnType<typeof useProvisionStore>) {
  provision.start()
  const socket = FakeSocket.instances[0]
  socket.readyState = 1
  socket.onopen?.()
  socket.onmessage?.({ data: JSON.stringify({ type: 'log', log_type: 'task', message: 'one', line: 1 }) })
  return socket
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', FakeSocket)
  FakeSocket.instances = []
  sessionStorage.clear()
  localStorage.clear()
  api.getNodes.mockResolvedValue([node('a')])
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('a sign-out (#21849)', () => {
  it('clears the provisioning run, closes its socket and empties the fleet list', async () => {
    const { auth, fleet, provision } = await signedIn()
    const socket = running(provision)
    expect([provision.logs.length, fleet.nodeList.length]).toEqual([1, 1])

    auth.token = null
    await flushPromises()

    expect([provision.status, provision.logs, provision.wsConnected]).toEqual(['idle', [], false])
    expect([socket.readyState, socket.onmessage]).toEqual([3, null])
    expect(fleet.nodeList).toEqual([])
  })

  it('a socket close or a poll answer from before it changes nothing', async () => {
    const { auth, provision } = await signedIn()
    const poll = deferred()
    api.getProvisionStatus.mockReturnValue(poll.promise)
    const socket = running(provision)
    const close = socket.onclose
    close?.() // the poller takes over and is still waiting at the sign-out

    auth.token = null
    await flushPromises()
    poll.resolve({ status: 'running', lines: ['one', 'two'], total_lines: 2, error: null })
    close?.()
    await vi.advanceTimersByTimeAsync(9000)

    expect([provision.status, provision.logs]).toEqual(['idle', []])
    expect(api.getProvisionStatus).toHaveBeenCalledTimes(1)
  })

  it('a change answered after it puts no node back and reads nothing', async () => {
    const { auth, fleet } = await signedIn()
    const registered = deferred()
    const renewed = deferred()
    api.registerNode.mockReturnValue(registered.promise)
    api.renewCertificate.mockReturnValue(renewed.promise)
    const registering = fleet.registerNode({} as Parameters<typeof fleet.registerNode>[0])
    const renewing = fleet.renewNodeCertificate('a')

    auth.token = null
    await flushPromises()
    registered.resolve(node('b'))
    renewed.resolve({})
    await Promise.all([registering, renewing])

    expect(fleet.nodeList).toEqual([])
    expect(api.getCertificateStatus).not.toHaveBeenCalled()
  })

  it('a node list answered after it opens no live updates', async () => {
    const list = deferred()
    api.getNodes.mockReturnValue(list.promise)
    const { auth, fleet } = await signedIn()

    auth.token = null
    await flushPromises()
    list.resolve([node('a')])
    await flushPromises()

    expect(fleet.nodeList).toEqual([])
    expect(events.connect).not.toHaveBeenCalled()
  })
})
