// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #21849: the provisioning log reads on from the server's offset, and a socket or read that was
 * replaced changes nothing.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useProvisionStore } from './provision'

const api = vi.hoisted(() => ({ getProvisionStatus: vi.fn() }))

vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => api }))
vi.mock('@/utils/authStorage', () => ({ readSlmToken: () => 'session-token' }))

class FakeSocket {
  static OPEN = 1
  static CONNECTING = 0
  static instances: FakeSocket[] = []
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null

  constructor(public url: string, public protocols?: string[]) {
    FakeSocket.instances.push(this)
  }

  open(): void {
    this.readyState = 1
    this.onopen?.()
  }

  emit(frame: object): void {
    this.onmessage?.({ data: JSON.stringify(frame) })
  }

  send(): void {}

  close(): void {
    this.readyState = 3
  }
}

const log = (line: number | undefined, message: string, log_type = 'task') => ({ type: 'log', log_type, message, line })

/** The server's log: a read from `since` answers the lines after it. */
function serverLog(lines: string[], status = 'running') {
  api.getProvisionStatus.mockImplementation(async (since: number) => ({
    status,
    lines: lines.slice(since),
    total_lines: lines.length,
    error: null,
  }))
}

function started() {
  const store = useProvisionStore()
  store.start()
  FakeSocket.instances[0].open()
  return { store, socket: FakeSocket.instances[0] }
}

const messages = (store: ReturnType<typeof useProvisionStore>) => store.logs.map((entry) => entry.message)

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', FakeSocket)
  FakeSocket.instances = []
  api.getProvisionStatus.mockReset()
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('provisioning log', () => {
  it('offers the session on the socket, which the server requires', () => {
    expect(started().socket.protocols).toEqual(['bearer', 'session-token'])
  })

  it('does not append a line again after the socket drops following a heartbeat', async () => {
    serverLog(['one', 'still running', 'three'])
    const { store, socket } = started()
    socket.emit(log(1, 'one'))
    socket.emit(log(2, 'still running', 'heartbeat'))
    socket.onclose?.()
    await vi.advanceTimersByTimeAsync(3000)
    expect(messages(store)).toEqual(['one', 'three'])
    expect(api.getProvisionStatus.mock.calls[0]).toEqual([2])
  })

  it('reads the lines the socket named but never delivered', async () => {
    serverLog(['one', 'two', 'three'])
    const { store, socket } = started()
    socket.emit(log(3, 'three'))
    await vi.advanceTimersByTimeAsync(0)
    socket.emit(log(2, 'two'))
    expect(messages(store)).toEqual(['one', 'two', 'three'])
  })

  it('reads what happened between the snapshot and the socket taking over', async () => {
    serverLog(['one'])
    const store = useProvisionStore()
    await store.restoreFromBackend()
    serverLog(['one', 'two'], 'completed')
    FakeSocket.instances[0].open()
    await vi.advanceTimersByTimeAsync(0)
    expect(messages(store)).toEqual(['one', 'two'])
    expect(store.isComplete).toBe(true)
  })

  it('shows a message that is not in the server log without moving the offset', () => {
    const { store, socket } = started()
    socket.emit(log(undefined, 'node is unreachable', 'warning'))
    socket.emit(log(1, 'one'))
    expect(messages(store)).toEqual(['node is unreachable', 'one'])
    expect(api.getProvisionStatus).not.toHaveBeenCalled()
  })
})

describe('socket and read lifecycle', () => {
  it('a replaced socket closing leaves the one in use alone', () => {
    const { store, socket } = started()
    socket.readyState = 2
    store.connectWs()
    FakeSocket.instances[1].open()
    socket.onclose?.()
    expect(store.wsConnected).toBe(true)
  })

  it('a read under way when the store is reset writes nothing', async () => {
    let answer!: (value: unknown) => void
    api.getProvisionStatus.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const { store, socket } = started()
    socket.onclose?.()
    await vi.advanceTimersByTimeAsync(9000)
    expect(api.getProvisionStatus).toHaveBeenCalledTimes(1)
    store.reset()
    answer({ status: 'completed', lines: ['late'], total_lines: 1, error: null })
    await vi.advanceTimersByTimeAsync(0)
    expect(store.status).toBe('idle')
    expect(store.logs).toEqual([])
  })

  it('a snapshot overtaken by a socket frame is dropped', async () => {
    let answer!: (value: unknown) => void
    api.getProvisionStatus.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const { store, socket } = started()
    const restoring = store.restoreFromBackend()
    socket.emit({ type: 'status', status: 'completed', elapsed_seconds: 3 })
    answer({ status: 'running', lines: [], total_lines: 0, error: null })
    await restoring
    expect(store.isComplete).toBe(true)
  })

  it('an idle answer ends a run the server no longer has', async () => {
    serverLog([], 'idle')
    const { store } = started()
    await store.restoreFromBackend()
    expect(store.status).toBe('idle')
  })

  it('a failed restore is recorded and thrown, apart from the run error', async () => {
    api.getProvisionStatus.mockRejectedValue(new Error('backend down'))
    const store = useProvisionStore()
    await expect(store.restoreFromBackend()).rejects.toThrow('backend down')
    expect(store.readError).toBe('backend down')
    expect(store.error).toBeNull()
  })

  it('writes the elapsed time from the locale', () => {
    const { store, socket } = started()
    socket.emit({ type: 'status', status: 'running', elapsed_seconds: 3725 })
    expect(store.elapsedFormatted).toBe('1h 2m 5s')
  })
})
