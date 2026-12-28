// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #12707: "no agents" and "no runs" are what the server answered. A load that failed says so instead.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '' }))

import HeartbeatMonitor from '../HeartbeatMonitor.vue'

const FIRST = { id: 'a1', name: 'Agent One', heartbeat_enabled: true }
const SECOND = { id: 'a2', name: 'Agent Two', heartbeat_enabled: true }
const RUN = { id: 'r1', status: 'completed', started_at: '2026-01-01T00:00:00Z' }
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const down = () => Promise.reject(new Error('down'))

let wrapper: ReturnType<typeof mount>

async function mountView(answer: (url: string) => Promise<unknown>) {
  get.mockImplementation(answer)
  wrapper = mount(HeartbeatMonitor, { props: { companyId: 'c1' }, global: { plugins: [i18n] } })
  await flushPromises()
}

const has = (id: string): boolean => wrapper.find(`[data-testid="${id}"]`).exists()

describe('HeartbeatMonitor: empty and failed are two things (#12707)', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    get.mockReset()
  })

  afterEach(() => {
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('says that there are no agents when the server says so', async () => {
    await mountView(() => Promise.resolve([]))

    expect(wrapper.get('[data-testid="agents-empty"]').text()).toContain(en.llc.heartbeat.noAgents)
    expect(has('agents-failed')).toBe(false)
  })

  it('says that the load failed, and Retry shows the agents', async () => {
    await mountView(down)
    expect(wrapper.get('[data-testid="agents-failed"]').text()).toContain(en.llc.heartbeat.loadFailed)
    expect(has('agents-empty')).toBe(false)

    get.mockImplementation(() => Promise.resolve([FIRST]))
    await wrapper.get('[data-testid="retry-agents"]').trigger('click')
    await flushPromises()

    expect(has('agents-failed')).toBe(false)
    expect(wrapper.text()).toContain('Agent One')
  })

  it('keeps the empty state while it refreshes', async () => {
    await mountView(() => Promise.resolve([]))
    get.mockImplementation(() => new Promise(() => {}))
    vi.advanceTimersByTime(15_000)
    await flushPromises()

    expect(get).toHaveBeenCalledTimes(2)
    expect(has('agents-empty')).toBe(true)
    expect(wrapper.text()).not.toContain(en.llc.heartbeat.loadingAgents)
  })

  it('shows no agent of the company before, not even when the next one fails to load', async () => {
    await mountView((url) => (url.includes('company_id=c1') ? Promise.resolve([FIRST]) : down()))
    expect(wrapper.text()).toContain('Agent One')

    await wrapper.setProps({ companyId: 'c2' })
    await flushPromises()

    expect(wrapper.text()).not.toContain('Agent One')
    expect(has('agents-failed')).toBe(true)
  })

  it('closes the replay log of a run when the company changes, also for an agent opened there', async () => {
    await mountView((url) => Promise.resolve(url.includes('/replay') ? null : url.includes('/runs') ? [RUN] : [FIRST]))
    await wrapper.get('.agent-row').trigger('click')
    await flushPromises()
    await wrapper.get('.btn-replay-log').trigger('click')
    await flushPromises()
    expect(wrapper.find('.replay-panel').exists()).toBe(true)

    await wrapper.setProps({ companyId: 'c2' })
    await flushPromises()
    await wrapper.get('.agent-row').trigger('click')
    await flushPromises()
    expect(wrapper.find('.replay-panel').exists()).toBe(false)
  })

  it('tells an agent without runs from runs that could not be loaded', async () => {
    await mountView((url) => Promise.resolve(url.includes('/runs') ? [] : [FIRST]))
    await wrapper.get('.agent-row').trigger('click')
    await flushPromises()
    expect(has('runs-empty')).toBe(true)

    get.mockImplementation(down)
    await wrapper.get('.agent-row').trigger('click')
    await flushPromises()
    expect(has('runs-empty')).toBe(false)
    expect(wrapper.get('[data-testid="runs-failed"]').text()).toContain(en.llc.heartbeat.runsLoadFailed)
  })

  it('does not show the runs of the agent that was opened before', async () => {
    let answerFirst: (runs: unknown[]) => void = () => {}
    const slow = new Promise<unknown[]>((resolve) => {
      answerFirst = resolve
    })
    await mountView((url) => {
      if (url.includes('/a1/runs')) return slow
      return Promise.resolve(url.includes('/runs') ? [] : [FIRST, SECOND])
    })
    const [first, second] = wrapper.findAll('.agent-row')
    await first.trigger('click')
    await second.trigger('click')
    await flushPromises()

    answerFirst([RUN])
    await flushPromises()

    expect(has('runs-empty')).toBe(true)
    expect(wrapper.findAll('.run-item')).toHaveLength(0)
  })
})
