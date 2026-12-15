// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23167: a surface change reconnects a socket mid-handshake. The abandoned handshake is closed with the rest of
// the cleanup, and its connect deadline can never close the replacement that took over the service.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Importing a service module starts its singleton, which connects on its own once Pinia is ready and would
// put a socket of its own in MockWebSocket's list mid-test. Mark both singletons initialised before they load.
vi.hoisted(() => {
  const win = window as unknown as Record<string, unknown>
  win._autobotWebSocketInitialized = true
  win._autobotLiveEventInitialized = true
})
import { createPinia, setActivePinia } from 'pinia'
import { GlobalWebSocketService } from '@/services/GlobalWebSocketService'
import { LiveEventService } from '@/services/LiveEventService'
import { useUserStore } from '@/stores/useUserStore'
import { MockWebSocket } from '../../test/mocks/websocket-mock'

const TOKEN = ['fixture', 'not-a-real', 'value'].join('.')
const DEADLINE_MS = 6000 // past both services' 5s connect deadline, short of the 30s heartbeat timeout

type Service = { connect(): Promise<void>; disconnect(): void }
const cases: Array<[string, () => Service]> = [
  ['LiveEventService', () => new LiveEventService()],
  ['GlobalWebSocketService', () => new GlobalWebSocketService()],
]

describe.each(cases)('%s handshake ownership', (_name, make) => {
  let service: Service | undefined
  beforeEach(() => {
    vi.useFakeTimers()
    setActivePinia(createPinia())
    useUserStore().authState.token = TOKEN
    MockWebSocket.clearInstances()
    MockWebSocket.mockImplementation()
  })
  afterEach(() => {
    service?.disconnect()
    MockWebSocket.restoreImplementation()
    vi.useRealTimers()
  })

  it('closes a socket still connecting when the service reconnects', async () => {
    service = make()
    void service.connect().catch(() => {})
    await vi.advanceTimersByTimeAsync(0)
    expect(MockWebSocket.getAllInstances()).toHaveLength(1) // the one this service opened, nothing else
    const abandoned = MockWebSocket.getLatestInstance()!
    expect(abandoned.readyState).toBe(MockWebSocket.CONNECTING)
    service.disconnect()
    expect(abandoned.close).toHaveBeenCalled()
  })

  it('an abandoned attempt\'s deadline never closes the replacement', async () => {
    service = make()
    void service.connect().catch(() => {})
    await vi.advanceTimersByTimeAsync(0)
    service.disconnect()
    expect(MockWebSocket.getAllInstances()).toHaveLength(1)
    void service.connect().catch(() => {})
    await vi.advanceTimersByTimeAsync(0)
    expect(MockWebSocket.getAllInstances()).toHaveLength(2) // the abandoned socket and its replacement
    const replacement = MockWebSocket.getLatestInstance()!
    replacement.close.mockClear()
    await vi.advanceTimersByTimeAsync(DEADLINE_MS) // every deadline of the first attempt has passed
    expect(replacement.close).not.toHaveBeenCalled()
  })
})
