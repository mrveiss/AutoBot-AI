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
import { HttpError } from '@autobot/ui'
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

describe('replayed lines and run identity (#21849)', () => {
  const read = (over: object) => ({ status: 'running', lines: [], total_lines: 0, error: null, ...over })

  it('a phase task in the raw output marks no phase, whatever the run reached', async () => {
    const lines = ['Provision Phase 4a: Backend', 'TASK [Provision Phase 0: Shared Dependencies] ****']
    api.getProvisionStatus.mockResolvedValue(
      read({ status: 'failed', lines, types: ['phase', 'info'], total_lines: 2, error: 'x', run: 1 }),
    )
    const store = useProvisionStore()
    await store.restoreFromBackend()
    expect(store.currentPhase).toBe('4a')
    expect([...store.completedPhases]).toEqual([])
    expect(store.logs.map((entry) => entry.type)).toEqual(['phase', 'info'])
  })

  it('a restore forgets the phases held before it', async () => {
    api.getProvisionStatus.mockResolvedValue(read({ run: 1 }))
    const store = useProvisionStore()
    store.currentPhase = '5a'
    store.completedPhases.add('4a')
    store.currentTask = 'old'
    await store.restoreFromBackend()
    expect([store.currentPhase, store.currentTask, store.completedPhases.size]).toEqual(['', '', 0])
  })

  it('a replayed heartbeat is no log row, and only the newest one of a live run is the task', async () => {
    const lines = ['Still running... [a]', 'one', 'Still running... [b]']
    api.getProvisionStatus.mockResolvedValue(
      read({ lines, types: ['heartbeat', 'task', 'heartbeat'], total_lines: 3, run: 1 }),
    )
    const store = useProvisionStore()
    await store.restoreFromBackend()
    expect(messages(store)).toEqual(['one'])
    expect(store.currentTask).toBe('Still running... [b]')
  })

  it('a read answered before the new run was named changes nothing, nor an older one after', async () => {
    let named!: (value: { run: number }) => void
    const store = useProvisionStore()
    store.start()
    const launching = store.launch(new Promise((resolve) => { named = resolve }))
    api.getProvisionStatus.mockResolvedValue(read({ status: 'completed', run: 1 }))
    await store.restoreFromBackend()
    expect(store.status).toBe('running')
    named({ run: 2 })
    await launching
    await store.restoreFromBackend()
    FakeSocket.instances[0].emit({ type: 'status', status: 'failed', run: 1 })
    expect(store.status).toBe('running')
  })

  it('does not ask again at once after a catch-up failed', async () => {
    api.getProvisionStatus.mockRejectedValue(new Error('down'))
    const { socket } = started()
    socket.emit(log(3, 'three'))
    await vi.advanceTimersByTimeAsync(0)
    socket.emit(log(4, 'four'))
    await vi.advanceTimersByTimeAsync(0)
    expect(api.getProvisionStatus).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(5000)
    socket.emit(log(5, 'five'))
    expect(api.getProvisionStatus).toHaveBeenCalledTimes(2)
  })
})

describe('lines around a replaced or ended run (#21849)', () => {
  it('reads a newer run from its first line, not from the old offset', async () => {
    const { store, socket } = started()
    socket.emit({ ...log(1, 'old one'), run: 1 })
    socket.emit({ ...log(2, 'old two'), run: 1 })
    const lines = ['new one', 'new two', 'new three']
    api.getProvisionStatus.mockImplementation(async (since: number) => ({
      status: 'running', lines: lines.slice(since), total_lines: lines.length, error: null, run: 2,
    }))
    socket.onclose?.()
    await vi.advanceTimersByTimeAsync(3000)
    expect(messages(store)).toEqual(lines)
    expect(api.getProvisionStatus.mock.calls.slice(0, 2).map((call) => call[0])).toEqual([2, 0])
  })

  it('reads the missing lines of a run that ended within the cool-down', async () => {
    api.getProvisionStatus.mockRejectedValueOnce(new Error('down'))
    const { store, socket } = started()
    socket.emit(log(2, 'two'))
    await vi.advanceTimersByTimeAsync(0)
    serverLog(['one', 'two'], 'completed')
    socket.emit({ type: 'status', status: 'completed', elapsed_seconds: 1 })
    await vi.advanceTimersByTimeAsync(0)
    expect(messages(store)).toEqual(['one', 'two'])
  })
})

describe('a run that ends before the socket opens (#21849)', () => {
  async function launched() {
    const store = useProvisionStore()
    store.start()
    await store.launch(Promise.resolve({ run: 1 }))
    await vi.advanceTimersByTimeAsync(0)
    return store
  }

  it('is read once the launch is answered, also when the socket never opens', async () => {
    serverLog(['one'], 'completed')
    const store = await launched()
    expect([store.status, messages(store)]).toEqual(['completed', ['one']])
    expect(FakeSocket.instances[0].readyState).toBe(3)
  })

  it('is read again when the socket opens after the run ended', async () => {
    serverLog(['one'])
    const store = await launched()
    expect(store.status).toBe('running')
    serverLog(['one', 'two'], 'completed')
    FakeSocket.instances[0].open()
    await vi.advanceTimersByTimeAsync(0)
    expect([store.status, messages(store)]).toEqual(['completed', ['one', 'two']])
  })

  it('is read again when the socket opens while the first read is still under way', async () => {
    let answerFirst = (_: object): void => {}
    api.getProvisionStatus.mockImplementationOnce(() => new Promise((resolve) => (answerFirst = resolve)))
    const store = await launched()
    serverLog(['one', 'two'], 'completed')
    FakeSocket.instances[0].open()
    await vi.advanceTimersByTimeAsync(0)
    answerFirst({ status: 'running', lines: ['one'], total_lines: 1, error: null })
    await vi.advanceTimersByTimeAsync(0)
    expect([store.status, messages(store)]).toEqual(['completed', ['one', 'two']])
  })

  it('is read again when the socket opens just after the first read failed', async () => {
    api.getProvisionStatus.mockRejectedValueOnce(new Error('down'))
    const store = await launched()
    serverLog(['one'], 'completed')
    FakeSocket.instances[0].open()
    await vi.advanceTimersByTimeAsync(0)
    expect([store.status, messages(store)]).toEqual(['completed', ['one']])
  })
})

describe('a run that could not be asked for (#21849)', () => {
  const running = { status: 'running', lines: ['one'], types: ['task'], total_lines: 1, error: null, run: 7 }

  async function launched(failure: unknown) {
    const { store, socket } = started()
    await store.launch(Promise.reject(failure))
    return { store, socket }
  }

  it('ends as failed with the server reason, and closes the connection', async () => {
    const { store, socket } = await launched(new HttpError(400, undefined, { detail: 'no nodes selected' }))
    expect([store.status, store.error]).toEqual(['failed', 'no nodes selected'])
    expect(socket.readyState).toBe(3)
    expect(store.logs).toEqual([])
    await vi.advanceTimersByTimeAsync(9000)
    expect(api.getProvisionStatus).not.toHaveBeenCalled()
  })

  it('shows the run already under way, and says so, without failing', async () => {
    api.getProvisionStatus.mockResolvedValue(running)
    const { store, socket } = await launched(new HttpError(409, undefined, { detail: 'already running' }))
    expect([store.status, store.error]).toEqual(['running', null])
    expect(messages(store)).toEqual(['one', expect.stringContaining('already under way')])
    expect(socket.readyState).toBe(1)
  })

  it.each([new TypeError('Failed to fetch'), new HttpError(504)])(
    'follows a run the server started although the answer was lost',
    async (failure) => {
      api.getProvisionStatus.mockResolvedValue(running)
      const { store, socket } = await launched(failure)
      expect([store.status, store.error]).toEqual(['running', null])
      expect(messages(store)).toEqual(['one'])
      expect(socket.readyState).toBe(1)
    },
  )

  it.each([
    ['no run is under way', () => api.getProvisionStatus.mockResolvedValue({ ...running, status: 'completed' })],
    ['the server cannot be asked', () => api.getProvisionStatus.mockRejectedValue(new Error('down'))],
  ])('ends as failed after a lost answer when %s', async (_, answer) => {
    answer()
    const { store, socket } = await launched(new TypeError('Failed to fetch'))
    expect([store.status, store.error]).toEqual(['failed', 'Failed to fetch'])
    expect(socket.readyState).toBe(3)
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
