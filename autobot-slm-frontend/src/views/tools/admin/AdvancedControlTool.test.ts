// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import AdvancedControlTool from './AdvancedControlTool.vue'
import { HttpError } from '@autobot/ui'
import { backendClient } from '@/testing/mockAutobotBackendClient'
import en from '@/locales/en.json'

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ token: 'test-token' }),
}))

// #12653: the tool now reaches the autobot backend through `useAutobotApi`,
// the SLM app's single client for that backend, instead of a private `fetch`.
// Mocking the shared backend client (`mockAutobotBackendClient`) keeps the assertions on the exact endpoint paths and
// HTTP verbs — the transport changed, the wire contract did not.
vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

// vue-i18n 11 requires app.use(); install a real i18n plugin since the
// template uses the global $t and the script uses useI18n().
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

/** Route each advanced-control endpoint to a canned payload. */
function payloadFor(url: string): unknown {
  if (url.includes('/streaming/capabilities')) {
    return { vnc_available: true, novnc_available: true, max_sessions: 5, supported_resolutions: ['1024x768'], supported_depths: [24] }
  }
  if (url.includes('/streaming/sessions')) {
    return { sessions: [{ session_id: 's1', user_id: 'u1', display: ':1', vnc_port: 5901, status: 'active', created_at: '2026-01-01T00:00:00Z' }], count: 1 }
  }
  if (url.includes('/takeover/status')) return { active: true }
  if (url.includes('/takeover/pending')) {
    return { pending_requests: [{ request_id: 'r1', trigger: 'MANUAL_REQUEST', reason: 'why', priority: 'HIGH', created_at: '2026-01-01T00:00:00Z' }], count: 1 }
  }
  if (url.includes('/takeover/active')) {
    return { active_sessions: [{ session_id: 'as1', human_operator: 'op', status: 'active' }], count: 1 }
  }
  return { success: true }
}

function mountTool() {
  return mount(AdvancedControlTool, { global: { plugins: [i18n] } })
}

describe('AdvancedControlTool', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
    backendClient.delete.mockReset()
    backendClient.get.mockImplementation(async (url: string) => payloadFor(url))
    backendClient.post.mockImplementation(async (url: string) => payloadFor(url))
    backendClient.delete.mockImplementation(async (url: string) => payloadFor(url))
  })

  it('loads all advanced-control endpoints on mount via useAutobotApi', async () => {
    const wrapper = mountTool()
    await flushPromises()
    const calls = backendClient.get.mock.calls.map((c) => c[0] as string)
    for (const suffix of ['/streaming/capabilities', '/streaming/sessions', '/takeover/status', '/takeover/pending', '/takeover/active']) {
      expect(calls).toContain(`/advanced-control${suffix}`)
    }
    // Rendered rows from the mocked payloads.
    expect(wrapper.text()).toContain('s1')
    expect(wrapper.text()).toContain('r1')
    expect(wrapper.text()).toContain('as1')
  })

  it('says Unknown when the backend cannot tell whether a desktop can be viewed', async () => {
    backendClient.get.mockImplementation(async (url: string) =>
      url.includes('/streaming/capabilities') ? { vnc_available: true, novnc_available: null } : payloadFor(url),
    )
    const wrapper = mountTool()
    await flushPromises()
    expect(wrapper.findAll('dd').map((cell) => cell.text())).toContain(en.tools.admin.advancedControlTool.unknown)
  })

  it('shows an error banner when a request fails', async () => {
    backendClient.get.mockRejectedValue(new HttpError(500, 'Internal Server Error'))
    const wrapper = mountTool()
    await flushPromises()
    expect(wrapper.find('[data-test="error"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="error"]').text()).toContain('500')
  })

  it('POSTs to /streaming/create when creating a session', async () => {
    const wrapper = mountTool()
    await flushPromises()
    const userInput = wrapper.findAll('input').find((i) => i.attributes('required') !== undefined)
    await userInput!.setValue('alice')
    // jsdom does not auto-submit a form on submit-button click; trigger submit directly.
    await wrapper.findAll('form')[0].trigger('submit')
    await flushPromises()
    const post = backendClient.post.mock.calls.find((c) => c[0] === '/advanced-control/streaming/create')
    expect(post).toBeTruthy()
    expect(post![1]).toMatchObject({ user_id: 'alice' })
  })

  it('DELETEs on terminate', async () => {
    const wrapper = mountTool()
    await flushPromises()
    await wrapper.find('[data-test="terminate-s1"]').trigger('click')
    await flushPromises()
    const del = backendClient.delete.mock.calls.find((c) => c[0] === '/advanced-control/streaming/s1')
    expect(del).toBeTruthy()
  })

  it('approves a pending takeover through the shared client', async () => {
    const wrapper = mountTool()
    await flushPromises()
    const operatorInput = wrapper.findAll('input').find((i) => i.attributes('placeholder') === en.tools.admin.advancedControlTool.operatorPlaceholder)
    await operatorInput!.setValue('op-1')
    await wrapper.find('[data-test="approve-r1"]').trigger('click')
    await flushPromises()
    const approve = backendClient.post.mock.calls.find((c) => c[0] === '/advanced-control/takeover/r1/approve')
    expect(approve).toBeTruthy()
    expect(approve![1]).toMatchObject({ human_operator: 'op-1' })
  })
})
