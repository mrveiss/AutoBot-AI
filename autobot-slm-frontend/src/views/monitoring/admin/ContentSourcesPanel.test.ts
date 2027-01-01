// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #12637: the content source reachability panel, with the probe shape GET /system/health answers.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import ContentSourcesPanel from './ContentSourcesPanel.vue'

const L = en.monitoring.contentSources
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const PROBE = {
  name: 'content_reach',
  status: 'degraded',
  detail: 'one backend down',
  data: { sources: { web: ['ddgs', 'jina'] }, live: { web: ['ddgs'] } },
}
let wrapper: VueWrapper

async function open() {
  wrapper = mount(ContentSourcesPanel, { global: { plugins: [i18n] } })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)

describe('ContentSourcesPanel (#12637)', () => {
  afterEach(() => wrapper.unmount())

  it('shows the probe status and which backends of each source answer', async () => {
    backendClient.get.mockResolvedValue({ probes: [PROBE] })
    await open()
    expect(backendClient.get).toHaveBeenCalledWith('/system/health')
    expect(at('content-sources-status').text()).toBe(L.degraded)
    expect(wrapper.text()).toContain('one backend down')
    const source = at('content-source').text()
    for (const text of ['web', `ddgs ${L.live}`, `jina ${L.down}`]) expect(source).toContain(text)
  })

  it('says the probe is not registered when the backend has none', async () => {
    backendClient.get.mockResolvedValue({ probes: [] })
    await open()
    expect(at('content-sources-status').text()).toBe(L.unavailable)
    expect(wrapper.text()).toContain(L.notRegistered)
    expect(wrapper.text()).toContain(L.noSources)
  })

  it('a probe that cannot be read is an error, not an empty list', async () => {
    backendClient.get.mockRejectedValue(HttpError.withDetail(503, 'Service Unavailable', 'aggregator is down'))
    await open()
    await vi.waitFor(() => expect(at('content-sources-failed').text()).toContain('aggregator is down'))
    expect(wrapper.text()).not.toContain(L.noSources)
  })
})
