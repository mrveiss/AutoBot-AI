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
import dashboardSource from '../ThreatIntelligenceDashboard.vue?raw'
import { createRouter, createMemoryHistory } from 'vue-router'
import en from '@/i18n/locales/en.json'

vi.mock('@/composables/security/useThreatIntelligence', () => ({
  useThreatIntelligence: () => ({
    fetchThreatIntelStatus: async () => ({
      any_service_configured: false,
      virustotal: { configured: false },
      urlvoid: { configured: false },
      cache_stats: { size: 0 },
    }),
    fetchDomainSecurityStats: async () => ({
      whitelist_count: 0,
      blacklist_count: 0,
      suspicious_tlds_count: 0,
      settings: null,
      threat_intelligence: null,
    }),
    checkUrl: vi.fn(),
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

  it('names the provider APIVoid via i18n and keeps no literal URLVoid label (#23063)', () => {
    const dash = (en as { security: { threatDashboard: Record<string, string> } }).security.threatDashboard
    expect(dash.urlVoid).toBe('APIVoid')
    expect(dash.virusTotal).toBe('VirusTotal')
    expect(dashboardSource).toContain("t('security.threatDashboard.urlVoid')")
    expect(dashboardSource).toContain("t('security.threatDashboard.virusTotal')")
    expect(dashboardSource).not.toContain('URLVoid:')
    expect(dashboardSource).not.toContain('VirusTotal:')
  })
})
