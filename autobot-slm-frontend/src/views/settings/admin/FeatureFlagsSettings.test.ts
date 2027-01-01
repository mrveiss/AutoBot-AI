// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17813: the feature flags page in the SLM, against the main backend's /admin/feature-flags and
// /admin/access-control routes.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import FeatureFlagsSettings from './FeatureFlagsSettings.vue'
import EndpointEnforcement from './EndpointEnforcement.vue'
import EnforcementModeSelector from './EnforcementModeSelector.vue'

const L = en.settings.featureFlags
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const STATUS_PATH = '/admin/feature-flags/status'
const METRICS_PATH = '/admin/access-control/metrics?days=7&include_details=true'
const status = () => ({
  success: true,
  data: { current_mode: 'log_only', history: [], endpoint_overrides: {}, total_endpoints_configured: 0 },
})
const METRICS = {
  success: true,
  data: { total_violations: 0, period_days: 7, by_endpoint: {}, by_user: {}, by_day: {}, current_mode: 'log_only' },
}
let wrapper: VueWrapper

async function open() {
  wrapper = mount(FeatureFlagsSettings, { global: { plugins: [i18n], stubs: { teleport: true } } })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)
const gets = (path: string) => backendClient.get.mock.calls.filter(([called]) => called === path)

describe('FeatureFlagsSettings (#17813)', () => {
  beforeEach(() => {
    backendClient.get.mockReset().mockImplementation(async (path: string) => (path === STATUS_PATH ? status() : METRICS))
    backendClient.put.mockReset().mockResolvedValue({ success: true })
    backendClient.delete.mockReset().mockResolvedValue({ success: true })
  })
  afterEach(() => wrapper.unmount())

  it('loads the status and the 7-day figures', async () => {
    await open()
    expect(backendClient.get).toHaveBeenCalledWith(STATUS_PATH)
    expect(backendClient.get).toHaveBeenCalledWith(METRICS_PATH)
  })

  it('stores a new mode, then reads the status again', async () => {
    await open()
    await at('enforcement-mode-enforced').trigger('click')
    await flushPromises()
    expect(backendClient.put).toHaveBeenCalledWith('/admin/feature-flags/enforcement-mode', { mode: 'enforced' })
    expect(gets(STATUS_PATH)).toHaveLength(2)
  })

  it('sets and removes an endpoint override, with the endpoint encoded into the path', async () => {
    await open()
    const overrides = wrapper.findComponent(EndpointEnforcement)
    overrides.vm.$emit('add', '/api/chat', 'enforced')
    await flushPromises()
    overrides.vm.$emit('remove', '/api/chat')
    await flushPromises()
    const path = '/admin/feature-flags/endpoint/%2Fapi%2Fchat'
    expect(backendClient.put).toHaveBeenCalledWith(path, { mode: 'enforced' })
    expect(backendClient.delete).toHaveBeenCalledWith(path)
  })

  it('keeps the status when only the figures fail, and says they failed', async () => {
    backendClient.get.mockImplementation(async (path: string) => {
      if (path === STATUS_PATH) return status()
      throw HttpError.withDetail(500, 'Error', 'no figures')
    })
    await open()
    expect(wrapper.findComponent(EnforcementModeSelector).props('currentMode')).toBe('log_only')
    expect(at('flags-metrics-failed').text()).toContain('no figures')
    expect(wrapper.text()).not.toContain(L.accessMetrics.noData)
  })

  it('a failed change of period keeps the controls, says so, and Retry reads both again', async () => {
    await open()
    backendClient.get.mockImplementation(async (path: string) => {
      if (path === STATUS_PATH) return status()
      throw HttpError.withDetail(500, 'Error', 'no figures')
    })
    await at('metrics-period').setValue('30')
    await flushPromises()
    expect(at('flags-metrics-failed').text()).toContain('no figures')
    expect(at('metrics-refresh').exists()).toBe(true)
    expect(wrapper.get<HTMLSelectElement>('[data-testid="metrics-period"]').element.value).toBe('30')
    expect(wrapper.text()).not.toContain(L.accessMetrics.noData)

    backendClient.get.mockClear().mockImplementation(async (path: string) => (path === STATUS_PATH ? status() : METRICS))
    await at('metrics-retry').trigger('click')
    await flushPromises()
    expect(gets(STATUS_PATH)).toHaveLength(1)
    expect(gets(METRICS_PATH.replace('days=7', 'days=30'))).toHaveLength(1)
    expect(at('flags-metrics-failed').exists()).toBe(false)
    expect(wrapper.text()).toContain(L.accessMetrics.noData)
  })

  it('lets only the newest figures answer count', async () => {
    await open()
    let answerOld: (reply: unknown) => void = () => undefined
    backendClient.get.mockImplementationOnce(() => new Promise((resolve) => (answerOld = resolve)))
    await at('metrics-period').setValue('14')
    await at('metrics-period').setValue('30')
    await flushPromises()
    answerOld({ success: true, data: { ...METRICS.data, total_violations: 5 } })
    await flushPromises()
    expect(wrapper.text()).toContain(L.accessMetrics.noData)
  })

  it('a refused status is an error, with no switches to press', async () => {
    backendClient.get.mockRejectedValue(HttpError.withDetail(403, 'Forbidden', 'administrators only'))
    await open()
    expect(at('flags-failed').text()).toContain('administrators only')
    expect(wrapper.findComponent(EnforcementModeSelector).exists()).toBe(false)
  })

  it('says so when a change is refused', async () => {
    backendClient.put.mockRejectedValue(HttpError.withDetail(500, 'Error', 'Failed to update mode'))
    await open()
    await at('enforcement-mode-enforced').trigger('click')
    await flushPromises()
    expect(at('flags-change-failed').text()).toContain('Failed to update mode')
  })
})
