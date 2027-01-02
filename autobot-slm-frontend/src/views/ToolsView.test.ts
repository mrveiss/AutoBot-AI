// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * ToolsView — remote-exec transport behaviour (#13140).
 *
 * ToolsView is the representative of the group that built its headers from
 * `authStore.getAuthHeaders()`, which returns `{}` when the store's `token`
 * ref is null. That ref is seeded from storage exactly once, at store
 * construction (`stores/auth.ts:66`), so any token that lands afterwards — a
 * login in another tab, a refresh through a different store instance — is
 * invisible to it and the SSH command was dispatched to a fleet node with no
 * credential at all.
 *
 * It is also the group with a genuine timeout hazard: every tool here runs a
 * command over SSH against a fleet node, so it must NOT inherit the client's
 * 30s default — a long ansible run that completes fine today would abort.
 *
 * Asserted end to end at the component boundary:
 *
 *   * the bearer is attached for a token that reached storage after the store
 *     was constructed;
 *   * the request carries an abort signal (there was no timeout at all before);
 *   * the SSH-backed endpoints get the long remote-exec budget, not the default;
 *   * the endpoint path, method and JSON payload are unchanged;
 *   * the backend's `detail` error body is still what the operator is shown.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import ToolsView from './ToolsView.vue'
import { useFleetStore } from '@/stores/fleet'
import { useAuthStore } from '@/stores/auth'
import { REMOTE_EXEC_TIMEOUT_MS } from '@/constants/api-timeouts'
import en from '@/locales/en.json'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn() }),
  useRoute: () => ({ params: {}, query: {} }),
}))

const TOKEN_KEY = 'slm_access_token'

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const NODE = {
  node_id: 'node-a',
  hostname: 'redis-host',
  ip_address: '10.0.0.9',
  ssh_user: 'autobot',
  ssh_port: 22,
  auth_method: 'key',
  status: 'online',
  roles: ['redis'],
}

/**
 * The view loads nodes on mount through the fleet store; seed the store's node
 * map directly so its own transport is not part of what this suite asserts.
 */
function seedFleet() {
  const fleet = useFleetStore()
  ;(fleet.nodes as unknown as Map<string, typeof NODE>).set(NODE.node_id, NODE)
}

async function mountTools() {
  const wrapper = mount(ToolsView, { global: { plugins: [i18n] } })
  // Let the on-mount `fleetStore.fetchNodes()` settle FIRST — it replaces the
  // node map wholesale, so seeding before it would be overwritten.
  await flushPromises()
  seedFleet()
  await flushPromises()
  return wrapper
}

/** Find the request this suite is about, ignoring any fleet-store traffic. */
function callTo(mock: ReturnType<typeof vi.fn>, path: string) {
  const call = mock.mock.calls.find((c) => String(c[0]).includes(path))
  expect(call, `no request to ${path}`).toBeDefined()
  return { url: String(call![0]), init: call![1] as RequestInit }
}

describe('ToolsView remote-exec transport', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  let originalLocation: Location

  beforeEach(() => {
    sessionStorage.clear()
    localStorage.clear()
    setActivePinia(createPinia())
    fetchMock = vi.fn().mockResolvedValue(jsonResponse({ nodes: [] }))
    vi.stubGlobal('fetch', fetchMock)

    originalLocation = window.location
    Object.defineProperty(window, 'location', {
      configurable: true,
      writable: true,
      value: { pathname: '/tools', href: '' } as unknown as Location,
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

  it('attaches a bearer that reached storage after the auth store was constructed', async () => {
    // Construct the store with NO session, then write the token — a login in
    // another tab, or a refresh through a different store instance.
    // `authStore.getAuthHeaders()` returned `{}` in exactly this state, so the
    // command was dispatched to the fleet with no credential at all.
    useAuthStore()
    sessionStorage.setItem(TOKEN_KEY, 'tools-token')
    const wrapper = await mountTools()

    fetchMock.mockResolvedValue(jsonResponse({ stdout: 'PONG', success: true }))
    const vm = wrapper.vm as unknown as {
      redisCommand: string
      runRedisCommand: () => Promise<void>
    }
    vm.redisCommand = 'PING'
    await vm.runRedisCommand()
    await flushPromises()

    const { init } = callTo(fetchMock, '/nodes/node-a/redis-command')
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer tools-token')
  })

  it('sends the exec to the API base with the same method and payload', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'tools-token')
    const wrapper = await mountTools()

    fetchMock.mockResolvedValue(jsonResponse({ stdout: 'PONG', success: true }))
    const vm = wrapper.vm as unknown as {
      redisCommand: string
      runRedisCommand: () => Promise<void>
    }
    vm.redisCommand = 'PING'
    await vm.runRedisCommand()
    await flushPromises()

    const { url, init } = callTo(fetchMock, '/nodes/node-a/redis-command')
    expect(url).toBe('/api/nodes/node-a/redis-command')
    expect(init.method).toBe('POST')
    // No port and no `redis-cli` from here: the backend adds the configured port and password (#23853).
    expect(JSON.parse(init.body as string)).toEqual({ command: 'PING' })
  })

  it('shows why a Redis command failed instead of an empty answer (#23853)', async () => {
    const wrapper = await mountTools()
    fetchMock.mockResolvedValue(jsonResponse({ success: false, stdout: '', stderr: 'Connection refused' }))
    const vm = wrapper.vm as unknown as { selectTool: (id: string) => void; runRedisCommand: () => Promise<void> }
    vm.selectTool('redis-cli')
    await vm.runRedisCommand()
    await flushPromises()

    expect(wrapper.get('[role="alert"]').text()).toContain('redis-host: Connection refused')
  })

  it('says which node answered a Redis command (#23853)', async () => {
    const wrapper = await mountTools()
    fetchMock.mockResolvedValue(jsonResponse({ success: true, stdout: 'PONG', stderr: '' }))
    const vm = wrapper.vm as unknown as { selectTool: (id: string) => void; runRedisCommand: () => Promise<void> }
    vm.selectTool('redis-cli')
    await vm.runRedisCommand()
    await flushPromises()

    expect(wrapper.text()).toContain('redis-host:\nPONG')
  })

  it('drops an answer that arrives after another tool was opened (#23853)', async () => {
    const wrapper = await mountTools()
    let answer: (response: Response) => void = () => {}
    fetchMock.mockImplementation(() => new Promise<Response>((resolve) => { answer = resolve }))
    const vm = wrapper.vm as unknown as {
      loading: boolean
      selectTool: (id: string) => void
      runRedisCommand: () => Promise<void>
    }
    vm.selectTool('redis-cli')
    const run = vm.runRedisCommand()
    await flushPromises()
    expect(vm.loading).toBe(true)

    vm.selectTool('log-viewer')
    expect(vm.loading).toBe(false)
    answer(jsonResponse({ success: true, stdout: 'PONG', stderr: '' }))
    await run
    await flushPromises()

    expect(wrapper.text()).not.toContain('PONG')
  })

  it("shows the backend's detail when the service log cannot be read (#16542)", async () => {
    const wrapper = await mountTools()
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'SSH connection refused' }, 502))
    const vm = wrapper.vm as unknown as {
      selectedNode: string
      selectedService: string
      selectTool: (id: string) => void
      getServiceLogs: () => Promise<void>
    }
    vm.selectTool('log-viewer')
    vm.selectedNode = 'node-a'
    vm.selectedService = 'redis'
    await vm.getServiceLogs()
    await flushPromises()

    const alert = wrapper.get('[role="alert"]').text()
    expect(alert).toContain('SSH connection refused')
    expect(alert).not.toContain('HTTP 502')
  })

  it("prints a node's health, and the backend's detail when it is refused (#21629)", async () => {
    const wrapper = await mountTools()
    const vm = wrapper.vm as unknown as {
      selectedNode: string
      selectTool: (id: string) => void
      runHealthCheck: () => Promise<void>
    }
    vm.selectTool('health-check')
    vm.selectedNode = 'node-a'
    const health = { status: 'degraded', cpu_percent: 12.34, memory_percent: 5, disk_percent: 6, services: [] }
    fetchMock.mockResolvedValue(jsonResponse(health))
    await vm.runHealthCheck()
    await flushPromises()

    expect(callTo(fetchMock, '/nodes/node-a/health').url).toContain('/api/nodes/node-a/health')
    expect(wrapper.text()).toContain('12.3')

    fetchMock.mockResolvedValue(jsonResponse({ detail: 'Node not found' }, 404))
    await vm.runHealthCheck()
    await flushPromises()

    expect(wrapper.get('[role="alert"]').text()).toContain('Node not found')
  })

  // Carried over from the removed FleetToolsTab's spec (#15640, #21629).
  it.each([
    ['an empty journal', '', true],
    ['a journal with lines', 'listening on the configured port', false],
  ])('says "No logs available" only for an empty journal: %s', async (_case, logs, empty) => {
    const wrapper = await mountTools()
    fetchMock.mockResolvedValue(jsonResponse({ service_name: 'redis', node_id: 'node-a', logs, lines_returned: 1 }))
    const vm = wrapper.vm as unknown as {
      selectedNode: string
      selectedService: string
      selectTool: (id: string) => void
      getServiceLogs: () => Promise<void>
    }
    vm.selectTool('log-viewer')
    vm.selectedNode = 'node-a'
    vm.selectedService = 'redis'
    await vm.getServiceLogs()
    await flushPromises()

    expect(wrapper.text().includes('No logs available')).toBe(empty)
    expect(wrapper.text()).toContain(logs)
  })

  it('leaves the SSH user and port to the backend when the node has none (#23436)', async () => {
    const wrapper = await mountTools()
    const fleet = useFleetStore()
    const bare = { ...NODE, node_id: 'node-b', ssh_user: undefined, ssh_port: undefined }
    ;(fleet.nodes as unknown as Map<string, typeof bare>).set('node-b', bare)
    fetchMock.mockResolvedValue(jsonResponse({ success: true }))
    const vm = wrapper.vm as unknown as { selectedNode: string; runNetworkTest: () => Promise<void> }
    vm.selectedNode = 'node-b'
    await vm.runNetworkTest()
    await flushPromises()

    const { init } = callTo(fetchMock, '/nodes/test-connection')
    expect(JSON.parse(init.body as string)).toEqual({ ip_address: '10.0.0.9', auth_method: 'key' })
  })

  it.each(['runAnsibleCommand', 'runRedisCommand'] as const)('gives %s the long budget, not the client default', async (run) => {
    // A raw fetch had no timeout; the client's 30s default would abort a long
    // ansible run. The abort must therefore fire on the remote-exec budget.
    vi.useFakeTimers()
    try {
      sessionStorage.setItem(TOKEN_KEY, 'tools-token')
      const wrapper = mount(ToolsView, { global: { plugins: [i18n] } })
      await flushPromises()
      seedFleet()
      await flushPromises()

      let captured: AbortSignal | undefined
      fetchMock.mockImplementation((_u: string, init: RequestInit) => {
        captured = init.signal as AbortSignal
        return new Promise(() => {}) // never settles — the timeout must abort it
      })

      const vm = wrapper.vm as unknown as {
        ansibleCommand: string
        redisCommand: string
        selectedNode: string
      } & Record<typeof run, () => Promise<void>>
      vm.selectedNode = 'node-a'
      vm.ansibleCommand = 'uptime'
      vm.redisCommand = 'PING'
      void vm[run]()
      await flushPromises()

      expect(captured).toBeInstanceOf(AbortSignal)
      // Still alive well past the 30s default the client would have applied.
      vi.advanceTimersByTime(30_000 + 1_000)
      expect(captured!.aborted).toBe(false)
      // Aborted once the remote-exec budget is spent.
      vi.advanceTimersByTime(REMOTE_EXEC_TIMEOUT_MS)
      expect(captured!.aborted).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it('gives the service-log fetch the long budget too, now that it goes through useNodeServices (#16256)', async () => {
    // The log fetch used to build its own raw request with the long budget
    // inline. It now goes through useNodeServices -> useSlmApi.getServiceLogs --
    // this proves that path still carries the budget, not the client's 30s
    // default, for this view too.
    vi.useFakeTimers()
    try {
      sessionStorage.setItem(TOKEN_KEY, 'tools-token')
      const wrapper = mount(ToolsView, { global: { plugins: [i18n] } })
      await flushPromises()
      seedFleet()
      await flushPromises()

      let captured: AbortSignal | undefined
      fetchMock.mockImplementation((_u: string, init: RequestInit) => {
        captured = init.signal as AbortSignal
        return new Promise(() => {}) // never settles — the timeout must abort it
      })

      const vm = wrapper.vm as unknown as {
        selectedNode: string
        selectedService: string
        getServiceLogs: () => Promise<void>
      }
      vm.selectedNode = 'node-a'
      vm.selectedService = 'redis'
      vm.getServiceLogs()
      await Promise.resolve()

      expect(captured).toBeInstanceOf(AbortSignal)
      // Still alive well past the 30s default the client would have applied.
      vi.advanceTimersByTime(30_000 + 1_000)
      expect(captured!.aborted).toBe(false)
      // Aborted once the remote-exec budget is spent.
      vi.advanceTimersByTime(REMOTE_EXEC_TIMEOUT_MS)
      expect(captured!.aborted).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it("still shows the backend's detail message when an exec is rejected", async () => {
    // The client's `HttpError` message is `HTTP 502: ...`; the panel has to show
    // its `detail`, which is what the backend actually said.
    sessionStorage.setItem(TOKEN_KEY, 'tools-token')
    const wrapper = await mountTools()

    fetchMock.mockResolvedValue(jsonResponse({ detail: 'node unreachable' }, 502))
    const vm = wrapper.vm as unknown as {
      redisCommand: string
      selectTool: (id: string) => void
      runRedisCommand: () => Promise<void>
    }
    // Open the Redis panel so the error region is actually rendered.
    vm.selectTool('redis-cli')
    vm.redisCommand = 'PING'
    await vm.runRedisCommand()
    await flushPromises()

    expect(wrapper.get('[role="alert"]').text()).toContain('node unreachable')
  })

  it("runs a shell command on the chosen node and shows the backend's detail when it is refused", async () => {
    sessionStorage.setItem(TOKEN_KEY, 'tools-token')
    const wrapper = await mountTools()
    const vm = wrapper.vm as unknown as {
      ansibleCommand: string
      selectedNode: string
      selectTool: (id: string) => void
      runAnsibleCommand: () => Promise<void>
    }
    vm.selectTool('ansible-runner')
    vm.selectedNode = 'node-a'
    vm.ansibleCommand = 'uptime'

    fetchMock.mockResolvedValue(jsonResponse({ stdout: 'up 3 days', stderr: '', success: true }))
    await vm.runAnsibleCommand()
    await flushPromises()
    const { url, init } = callTo(fetchMock, '/nodes/node-a/exec')
    expect(url).toBe('/api/nodes/node-a/exec')
    expect(JSON.parse(init.body as string)).toEqual({ command: 'uptime' })
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer tools-token')
    expect(wrapper.text()).toContain('up 3 days')

    fetchMock.mockResolvedValue(jsonResponse({ detail: 'node unreachable' }, 502))
    await vm.runAnsibleCommand()
    await flushPromises()
    const alert = wrapper.get('[role="alert"]').text()
    expect(alert).toContain('node unreachable')
    expect(alert).not.toContain('HTTP 502')
    expect(wrapper.text()).not.toContain('up 3 days')
  })

  it('shows a shell command that failed as an error, with what it had printed', async () => {
    const wrapper = await mountTools()
    const vm = wrapper.vm as unknown as {
      ansibleCommand: string
      selectedNode: string
      selectTool: (id: string) => void
      runAnsibleCommand: () => Promise<void>
    }
    vm.selectTool('ansible-runner')
    vm.selectedNode = 'node-a'
    vm.ansibleCommand = 'sleep 999'
    // The route answers 200 when the command timed out or exited with an error.
    fetchMock.mockResolvedValue(jsonResponse({ stdout: 'step 1', stderr: 'Command timed out', success: false }))
    await vm.runAnsibleCommand()
    await flushPromises()

    const alert = wrapper.get('[role="alert"]').text()
    expect(alert).toContain('step 1')
    expect(alert).toContain('Command timed out')
  })

  it('clears the session and redirects when an exec is rejected as unauthorised', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'expired-token')
    const wrapper = await mountTools()

    fetchMock.mockResolvedValue(jsonResponse({ detail: 'Not authenticated' }, 401))
    const vm = wrapper.vm as unknown as {
      redisCommand: string
      runRedisCommand: () => Promise<void>
    }
    vm.redisCommand = 'PING'
    await vm.runRedisCommand()
    await flushPromises()

    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    // #18892: the base-aware login URL carries the current route back as ?redirect=
    expect(window.location.href).toBe('/login?redirect=%2Ftools')
  })
})
