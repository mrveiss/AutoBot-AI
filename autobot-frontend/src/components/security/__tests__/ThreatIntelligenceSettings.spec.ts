// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Component tests for the Threat Intelligence settings page (#22614).
 *
 * The page used to take VirusTotal / URLVoid keys and discard them. Secrets have one
 * home (/secrets), so the page now only reports status and links there. These tests
 * pin: no credential input, a link to /secrets per provider, real configured status,
 * quota exhaustion surfaced, and no control that does nothing.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createRouter, createMemoryHistory } from 'vue-router'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  default: { get: (...args: unknown[]) => get(...args) },
}))

import ThreatIntelligenceSettings from '../ThreatIntelligenceSettings.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'en',
  fallbackLocale: 'en',
  messages: { en },
  missingWarn: false,
  fallbackWarn: false,
})

const router = createRouter({
  history: createMemoryHistory(),
  routes: [{ path: '/secrets', component: { template: '<div />' } }],
})

const quota = (used: number, exhausted: boolean) => ({
  day: { limit: 500, used, exhausted },
  month: { limit: 15500, used, exhausted: false },
  exhausted,
})

//: What the backend returns in key_urls; the page must render exactly these hrefs (#23063).
const KEY_URLS = {
  virustotal: 'https://vt.example.test/key',
  urlvoid: 'https://apivoid.example.test/key',
}

function respond(virustotal: Record<string, unknown>, urlvoid: Record<string, unknown>) {
  get.mockImplementation(async (url: string) => {
    if (url.endsWith('/security/threat-intel/status')) {
      return {
        data: {
          any_service_configured: Boolean(virustotal.configured || urlvoid.configured),
          virustotal,
          urlvoid,
          cache_stats: { size: 3 },
          key_urls: KEY_URLS,
        },
      }
    }
    return { data: { success: true, stats: { settings: { require_https: true, check_dns: false, max_redirects: 4 } } } }
  })
}

async function mountPage(): Promise<VueWrapper> {
  const wrapper = mount(ThreatIntelligenceSettings, { global: { plugins: [i18n, router] } })
  await flushPromises()
  return wrapper
}

describe('ThreatIntelligenceSettings (#22614)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    respond(
      { configured: true, requests_per_minute: 4, remaining_requests: 2, quota: quota(10, false) },
      { configured: false, requests_per_minute: 10, remaining_requests: 10, quota: null },
    )
  })

  it('has no credential input of its own', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    expect(wrapper.findAll('input').length).toBe(0)
  })

  it('links each provider to /secrets', async () => {
    const wrapper = await mountPage()
    const links = wrapper.findAll('a[href="/secrets"]')
    expect(links.length).toBe(2)
  })

  it('takes each get-key link from the status response, not a literal in the page (#23063)', async () => {
    const wrapper = await mountPage()
    for (const id of ['virustotal', 'urlvoid'] as const) {
      const href = wrapper.find(`[data-provider="${id}"] a.external-link`).attributes('href')
      expect(href).toBe(KEY_URLS[id])
    }
  })

  it('shows configured / not configured from the status endpoint', async () => {
    const wrapper = await mountPage()
    const vt = wrapper.find('[data-provider="virustotal"]').text()
    const uv = wrapper.find('[data-provider="urlvoid"]').text()
    expect(vt).toContain(en.security.threatSettings.configured)
    expect(uv).toContain(en.security.threatSettings.notConfigured)
  })

  it('shows the real per-minute limit and quota usage, not a literal fallback', async () => {
    const wrapper = await mountPage()
    const vt = wrapper.find('[data-provider="virustotal"]').text()
    expect(vt).toContain('4 req/min')
    expect(vt).toContain('10 of 500 used')
    expect(vt).toContain('10 of 15500 used')
  })

  it('surfaces an exhausted quota', async () => {
    respond({ configured: true, requests_per_minute: 4, remaining_requests: 0, quota: quota(500, true) }, {})
    const wrapper = await mountPage()
    expect(wrapper.find('[data-provider="virustotal"]').text()).toContain(
      en.security.threatSettings.quotaExhausted,
    )
    expect(wrapper.find('[data-provider="urlvoid"]').text()).not.toContain(
      en.security.threatSettings.quotaExhausted,
    )
  })

  it('no longer tells the user to edit .env and restart', async () => {
    const wrapper = await mountPage()
    expect(wrapper.text()).not.toContain('.env')
    expect(wrapper.text()).not.toContain('VIRUSTOTAL_API_KEY')
    expect(wrapper.text()).not.toContain('Restart the backend')
  })

  it('has no Save or Clear Cache control that does nothing', async () => {
    const wrapper = await mountPage()
    const labels = wrapper.findAll('button').map((b) => b.text())
    expect(labels).toEqual([en.security.threatSettings.refreshStatus])
  })

  it('shows domain settings read-only from the stats endpoint', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('input[type="checkbox"]').exists()).toBe(false)
    expect(wrapper.text()).toContain(en.security.threatSettings.domainSettingsReadOnly)
    expect(wrapper.text()).toContain(en.security.threatSettings.disabledValue)
  })

  it('shows a load error and no default values when a request rejects', async () => {
    get.mockRejectedValue(new Error('network down'))
    const wrapper = await mountPage()
    expect(wrapper.text()).toContain(en.security.threatSettings.loadFailed)
    expect(wrapper.find('[data-provider="virustotal"]').exists()).toBe(false)
    expect(wrapper.find('.domain-settings').exists()).toBe(false)
    expect(wrapper.find('.status-banner').exists()).toBe(false)
  })

  it('recovers through the retry button once the requests succeed', async () => {
    get.mockRejectedValueOnce(new Error('network down'))
    const wrapper = await mountPage()
    expect(wrapper.text()).toContain(en.security.threatSettings.loadFailed)
    respond({ configured: true, requests_per_minute: 4, remaining_requests: 2, quota: null }, { configured: false })
    const retry = wrapper.findAll('button').find((b) => b.text() === en.security.threatSettings.retry)
    await retry!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.security.threatSettings.loadFailed)
    expect(wrapper.find('[data-provider="virustotal"]').exists()).toBe(true)
  })

  it('keeps a legitimately returned false flag and zero redirects visible after a successful load', async () => {
    get.mockImplementation(async (url: string) =>
      url.endsWith('/security/threat-intel/status')
        ? { data: { any_service_configured: false, virustotal: null, urlvoid: null, cache_stats: null } }
        : { data: { success: true, stats: { settings: { require_https: false, check_dns: false, max_redirects: 0 } } } },
    )
    const wrapper = await mountPage()
    const values = wrapper.findAll('.domain-settings .stat-value').map((v) => v.text())
    expect(values).toEqual([en.security.threatSettings.disabledValue, en.security.threatSettings.disabledValue, '0'])
  })
})
