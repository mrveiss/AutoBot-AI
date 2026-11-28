// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21136: the panel shows who paused an agent by name and never sends the actor itself.
// #21377: it sends stable reason codes, never English text, and renders them through i18n.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

// The panel uses the canonical apiClient verbs, which throw an HttpError on a non-2xx answer (#22186).
const get = vi.fn()
const post = vi.fn()
const put = vi.fn()
vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: (...a: unknown[]) => get(...a),
    post: (...a: unknown[]) => post(...a),
    put: (...a: unknown[]) => put(...a),
  },
}))
vi.mock('@/composables/useEventBus', () => ({
  useEventBus: () => ({ subscribe: () => () => {}, unsubscribe: vi.fn() }),
}))

import HeartbeatPanel from '../HeartbeatPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

function config(over: Record<string, unknown>) {
  return {
    agent_id: 'a1',
    heartbeat_enabled: true,
    status: 'paused',
    paused_reason: 'r',
    paused_at: '2026-11-08T10:00:00Z',
    paused_by: 'principal-7',
    heartbeat_interval_seconds: 300,
    max_run_duration_seconds: 600,
    ...over,
  }
}

async function load(cfg: Record<string, unknown>) {
  get.mockImplementation(async (url: string) => (url.endsWith('/config') ? cfg : []))
  post.mockResolvedValue(cfg)
  const wrapper = mount(HeartbeatPanel, { global: { plugins: [i18n] } })
  await wrapper.find('#agent-id-input').setValue('a1')
  await wrapper.find('.btn-load').trigger('click')
  await flushPromises()
  return wrapper
}

describe('HeartbeatPanel paused-by', () => {
  beforeEach(() => vi.resetAllMocks())

  it('renders the resolved display name, not the principal id', async () => {
    const w = await load(config({ paused_by_name: 'Alice A' }))
    expect(w.text()).toContain('Alice A')
    expect(w.text()).not.toContain('principal-7')
  })

  it('renders the translated System label for a system actor', async () => {
    const w = await load(config({ paused_by: 'system:budget', paused_by_name: null }))
    expect(w.text()).toContain('System')
    expect(w.text()).not.toContain('system:budget')
  })

  it('sends no paused_by when pausing', async () => {
    const w = await load(config({ status: 'active', paused_by: null }))
    await w.find('.btn-pause').trigger('click')
    await flushPromises()
    const call = post.mock.calls.find((c) => String(c[0]).endsWith('/pause'))
    expect(call).toBeDefined()
    expect(call![1]).toEqual({ reason: 'manual_pause_ui' })
  })
})

describe('HeartbeatPanel reasons (#21377)', () => {
  beforeEach(() => vi.resetAllMocks())

  it('sends the manual wakeup reason as a code', async () => {
    const w = await load(config({ status: 'active', paused_by: null }))
    await w.find('.btn-queue').trigger('click')
    await flushPromises()
    const call = post.mock.calls.find((c) => String(c[0]).endsWith('/wakeup'))
    expect(call).toBeDefined()
    expect(call![1]).toEqual({ priority: 0, reason: 'manual_wakeup_ui' })
  })

  it('renders a known reason code through its i18n key, not the raw code', async () => {
    const w = await load(config({ paused_reason: 'manual_pause_ui' }))
    expect(w.text()).toContain(en.agent.heartbeatReasons.manual_pause_ui)
    expect(w.text()).not.toContain('manual_pause_ui')
  })

  it('renders a legacy free-text reason unchanged', async () => {
    const w = await load(config({ paused_reason: 'Manual pause from UI (legacy)' }))
    expect(w.text()).toContain('Manual pause from UI (legacy)')
  })
})

describe('HeartbeatPanel wakeup reason (#22091)', () => {
  beforeEach(() => vi.resetAllMocks())

  it('renders a legacy free-text wakeup reason unchanged', async () => {
    const legacy = { id: 'w1', agent_id: 'a1', status: 'queued', priority: 0, reason: 'Nightly sync requested by ops', created_at: '2026-11-08T10:00:00Z' }
    get.mockImplementation(async (url: string) => {
      if (url.endsWith('/config')) return config({ status: 'active', paused_by: null })
      return url.endsWith('/wakeup') ? [legacy] : []
    })
    const w = mount(HeartbeatPanel, { global: { plugins: [i18n] } })
    await w.find('#agent-id-input').setValue('a1')
    await w.find('.btn-load').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('Nightly sync requested by ops')
  })
})

describe('HeartbeatPanel refused actions (#22186)', () => {
  beforeEach(() => vi.resetAllMocks())

  it('shows the server detail of a 409 from run-now as plain text', async () => {
    const w = await load(config({ status: 'active', paused_by: null }))
    const detail = 'Agent is not active, so it cannot be run now'
    post.mockRejectedValue(HttpError.withDetail(409, 'Conflict', detail))
    await w.find('.btn-trigger').trigger('click')
    await flushPromises()
    const banner = w.find('.error-banner')
    expect(banner.text()).toBe(detail)
    expect(banner.text()).not.toContain('{')
    expect(banner.text()).not.toContain('Error:')
  })

  it('falls back to a status-keyed i18n message when the server sent no detail', async () => {
    const w = await load(config({ status: 'active', paused_by: null }))
    post.mockRejectedValue(new HttpError(409))
    await w.find('.btn-trigger').trigger('click')
    await flushPromises()
    expect(w.find('.error-banner').text()).toBe(en.agent.heartbeatErrors.conflict)
  })

  it('shows the i18n text, not raw JSON, for a 422 with an array detail on save config', async () => {
    const w = await load(config({ status: 'active', paused_by: null }))
    const detail = [{ loc: ['body', 'heartbeat_interval_seconds'], msg: 'ensure this value is greater than 0', type: 'value_error' }]
    put.mockRejectedValue(new HttpError(422, 'Unprocessable Entity', { detail }))
    await w.find('.btn-save').trigger('click')
    await flushPromises()
    const text = w.find('.error-banner').text()
    expect(text).toBe(en.agent.heartbeatErrors.invalid)
    expect(text).not.toContain('{')
    expect(text).not.toContain('[')
  })
})
