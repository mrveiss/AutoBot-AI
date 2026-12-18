// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Component tests for the Threat Intelligence dashboard setup guide (#22614).
 *
 * Keys live on /secrets only. With no provider configured the dashboard must point
 * there and must not tell the user to set environment variables or restart.
 */

import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createRouter, createMemoryHistory } from 'vue-router'
import en from '@/i18n/locales/en.json'

const mocks = vi.hoisted(() => ({
  configured: false,
  checkUrl: vi.fn(),
}))

vi.mock('@/composables/security/useThreatIntelligence', () => ({
  useThreatIntelligence: () => ({
    fetchThreatIntelStatus: async () => ({
      any_service_configured: mocks.configured,
      virustotal: { configured: mocks.configured },
      urlvoid: { configured: mocks.configured },
      cache_stats: { size: 0 },
    }),
    fetchDomainSecurityStats: async () => ({
      whitelist_count: 0,
      blacklist_count: 0,
      suspicious_tlds_count: 0,
      settings: null,
      threat_intelligence: null,
    }),
    checkUrl: mocks.checkUrl,
  }),
}))

import ThreatIntelligenceDashboard from '../ThreatIntelligenceDashboard.vue'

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

describe('ThreatIntelligenceDashboard setup guide (#22614)', () => {
  async function mountGuide() {
    const wrapper = mount(ThreatIntelligenceDashboard, { global: { plugins: [i18n, router] } })
    await flushPromises()
    return wrapper
  }

  it('has no credential input', async () => {
    const wrapper = await mountGuide()
    expect(wrapper.find('.setup-guide').exists()).toBe(true)
    expect(wrapper.find('.setup-guide input').exists()).toBe(false)
  })

  it('links to /secrets', async () => {
    const wrapper = await mountGuide()
    expect(wrapper.find('.setup-guide a[href="/secrets"]').exists()).toBe(true)
  })

  it('does not tell the user to set env vars or restart', async () => {
    const wrapper = await mountGuide()
    const text = wrapper.text()
    expect(text).not.toContain('.env')
    expect(text).not.toContain('VIRUSTOTAL_API_KEY')
    expect(text).not.toContain('URLVOID_API_KEY')
    expect(text).not.toContain('environment variable')
    expect(text).not.toContain('Restart the backend')
  })

  it('no locale carries the obsolete env/restart keys', () => {
    const dash = (en as { security: { threatDashboard: Record<string, string> } }).security.threatDashboard
    for (const key of ['noServicesEnvHint', 'setupStepVirusTotal', 'setupStepUrlVoid', 'setupStepRestart']) {
      expect(dash[key]).toBeUndefined()
    }
  })

  it('renders the APIVoid and VirusTotal source labels from i18n, never URLVoid (#23063)', async () => {
    mocks.configured = true
    mocks.checkUrl.mockResolvedValue({
      success: true,
      url: 'https://example.test',
      overall_score: 0.9,
      threat_level: 'safe',
      virustotal_score: 0.8,
      urlvoid_score: 0.7,
      sources_checked: 2,
      cached: false,
    })
    try {
      const wrapper = await mountGuide()
      await wrapper.find('input.url-input').setValue('https://example.test')
      await wrapper.find('input.url-input').trigger('keyup.enter')
      await flushPromises()
      const names = wrapper.findAll('.source-name').map((n) => n.text())
      expect(names).toContain('VirusTotal:')
      expect(names).toContain('APIVoid:')
      expect(wrapper.text()).not.toContain('URLVoid')
    } finally {
      mocks.configured = false
    }
  })
})
