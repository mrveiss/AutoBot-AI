// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The Agent Activity Monitor says why it has nothing to show, and tries again when that can pass (#21941).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import { HttpError, RequestTimeoutError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import { AGENT_RETRY_BASE_MS } from '@/composables/visualizations/useAgentActivityData'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { get } }))

import AgentActivityVisualization from '../AgentActivityVisualization.vue'
import { useUserStore, type UserProfile } from '@/stores/useUserStore'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const A = en.visualizations.agentActivity
const POLL_MS = 30000
let widget: VueWrapper
let router: ReturnType<typeof createRouter>

/** A router with the rule of the real one: the login page is for people who are signed out. */
function routerWithLogin() {
  const page = { template: '<p />' }
  const routes = [{ path: '/', component: page }, { path: '/agents', component: page }, { path: '/login', name: 'login', component: page }]
  const made = createRouter({ history: createMemoryHistory(), routes })
  made.beforeEach((to) => (to.path === '/login' && useUserStore().isAuthenticated ? '/' : true))
  return made
}

/** The widget without its own polling, unless asked for, so that only the retry can ask again. */
async function render(failure: Error, refreshInterval = 0) {
  get.mockImplementation(async (url: string) => {
    if (url.includes('/agents/status')) throw failure
    return { tasks: [] }
  })
  widget = mount(AgentActivityVisualization, {
    props: { refreshInterval },
    global: { plugins: [i18n, router], stubs: { Icon: true } },
  })
  await flushPromises()
}

const signIn = (token: string) =>
  localStorage.setItem('autobot_auth', JSON.stringify({ isAuthenticated: true, token }))

const statusCalls = () => get.mock.calls.filter(([url]) => String(url).includes('/agents/status')).length

describe('Agent Activity Monitor, when the agents could not be read', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    localStorage.clear()
    setActivePinia(createPinia())
    router = routerWithLogin()
  })
  afterEach(() => {
    widget.unmount()
    vi.useRealTimers()
  })

  it('asks to sign in again after a 401, and does not try again', async () => {
    await render(new HttpError(401, 'Unauthorized'), POLL_MS)
    expect(widget.text()).toContain(A.sessionExpired)
    await vi.advanceTimersByTimeAsync(POLL_MS * 3)
    expect(statusCalls()).toBe(1)
  })

  it('stays on the page after a rejected token, forgets that token and asks no more', async () => {
    signIn('old')
    const user = useUserStore()
    user.login({ id: 'u', username: 'u', displayName: 'U', role: 'user' } as UserProfile, { token: 'old' })
    await render(new HttpError(401, 'Unauthorized'), POLL_MS)
    await vi.dynamicImportSettled()
    expect(get.mock.calls.every(([, options]) => options.keepSessionOn401)).toBe(true)
    expect(widget.text()).toContain(A.sessionExpired)
    expect([localStorage.getItem('autobot_auth'), user.isAuthenticated]).toEqual([null, false])
    await vi.advanceTimersByTimeAsync(POLL_MS * 3)
    expect(statusCalls()).toBe(1)
  })

  it('keeps a session that began while the rejected request was under way', async () => {
    signIn('old')
    get.mockImplementation(async () => {
      await Promise.resolve() // both reads are under way with the old token
      signIn('new')
      throw new HttpError(401, 'Unauthorized')
    })
    widget = mount(AgentActivityVisualization, {
      props: { refreshInterval: 0 },
      global: { plugins: [i18n, router], stubs: { Icon: true } },
    })
    await flushPromises()
    expect(localStorage.getItem('autobot_auth')).toContain('new')
  })

  it('leads to the login page although the store still counts the person as signed in', async () => {
    const user = useUserStore()
    user.login({ id: 'u', username: 'u', displayName: 'U', role: 'user' } as UserProfile, { token: 't' })
    await router.push('/agents')
    await render(new HttpError(401, 'Unauthorized'))
    await widget.get('a[href^="/login"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.redirect).toBe('/agents') // the page the widget is on (#14080)
  })

  it('says that the service is unavailable and tries again, each time after a longer pause', async () => {
    await render(new HttpError(502, 'Bad Gateway'))
    expect(widget.text()).toContain(A.serviceUnavailable)
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS)
    expect(statusCalls()).toBe(2)
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS)
    expect(statusCalls()).toBe(2)
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS)
    expect(statusCalls()).toBe(3)
  })

  it('counts no answer in time as an unavailable service', async () => {
    await render(new RequestTimeoutError(1000))
    expect(widget.text()).toContain(A.serviceUnavailable)
  })

  it('does not call an answer that it cannot read a lost connection', async () => {
    await render(new HttpError(502, 'Bad Gateway'))
    get.mockResolvedValue({ agents: 'none' })
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS)
    expect(widget.text()).toContain(A.loadError)
  })

  it('waits for a slow answer instead of asking again and dropping it', async () => {
    await render(new HttpError(404, 'Not Found'), POLL_MS)
    let fail: (e: Error) => void = () => {}
    get.mockImplementation((url: string) =>
      url.includes('/agents/status') ? new Promise((_, reject) => (fail = reject)) : Promise.resolve({ tasks: [] }),
    )
    const before = statusCalls()
    await vi.advanceTimersByTimeAsync(POLL_MS * 3)
    expect(statusCalls()).toBe(before + 1)
    fail(new HttpError(504, 'Gateway Timeout'))
    await flushPromises()
    expect(widget.text()).toContain(A.serviceUnavailable)
  })

  it('asks again after a 401 once the person has signed in elsewhere', async () => {
    await render(new HttpError(401, 'Unauthorized'), POLL_MS)
    signIn('t')
    get.mockResolvedValue({ agents: [] })
    await vi.advanceTimersByTimeAsync(POLL_MS)
    expect(widget.text()).toContain(A.noAgents)
  })

  it('leaves asking to the retry while that is at work', async () => {
    await render(new HttpError(502, 'Bad Gateway'), AGENT_RETRY_BASE_MS / 2)
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS * 0.9)
    expect(statusCalls()).toBe(1)
  })

  it('says offline after a network error, and recovers without a reload', async () => {
    await render(new TypeError('Failed to fetch'))
    expect(widget.text()).toContain(A.offline)
    get.mockResolvedValue({ agents: [] })
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS)
    expect(widget.text()).toContain(A.noAgents)
  })

  it('stops trying when the widget goes away', async () => {
    await render(new HttpError(503, 'Service Unavailable'))
    widget.unmount()
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS * 20)
    expect(statusCalls()).toBe(1)
  })

  it('ends a retry that is under way when the widget goes away', async () => {
    await render(new HttpError(503, 'Service Unavailable'))
    get.mockReturnValue(new Promise(() => {}))
    await vi.advanceTimersByTimeAsync(AGENT_RETRY_BASE_MS)
    const { signal } = get.mock.calls.at(-1)![1]
    expect([statusCalls(), signal.aborted]).toEqual([2, false])
    widget.unmount()
    expect(signal.aborted).toBe(true)
  })
})
