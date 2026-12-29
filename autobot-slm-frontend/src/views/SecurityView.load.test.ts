// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// The route decides which tab of the security page is open, so opening it by a link or with Back
// loads its data, and a list that did not load never reads as an empty one (#14778).

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'

const route = reactive({ params: { tab: 'overview' } })
const api = {
  getSecurityOverview: vi.fn(),
  getAuditLogs: vi.fn(),
  getTlsEndpoints: vi.fn(),
  getFleetCerts: vi.fn(),
  getSecurityEvents: vi.fn(),
  getThreatSummary: vi.fn(),
  getSecurityPolicies: vi.fn(),
}

vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push: (to: { params: { tab: string } }) => { route.params.tab = to.params.tab } }),
}))
vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => api }))

import SecurityView from './SecurityView.vue'

const S = en.securityView
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

// The views share the reactive route, so one that stays mounted would load its tab in a later test too.
enableAutoUnmount(afterEach)

const summary = (total: number) => ({ total_threats: total, critical: 0, high: 0, medium: 0, low: 0, resolved: 0 })

async function open(tab: string) {
  route.params.tab = tab
  const wrapper = mount(SecurityView, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('SecurityView loads the tab the route names (#14778)', () => {
  beforeEach(() => {
    api.getSecurityOverview.mockReset().mockResolvedValue({
      security_score: 100, active_threats: 0, failed_logins_24h: 0, policy_violations: 0, recent_events: [],
    })
    api.getAuditLogs.mockReset().mockResolvedValue({ logs: [], total: 0 })
    api.getTlsEndpoints.mockReset().mockResolvedValue({ endpoints: [], total: 0, expiring_soon: 0 })
    api.getFleetCerts.mockReset().mockResolvedValue([])
    api.getSecurityEvents.mockReset().mockResolvedValue({ events: [], total: 0 })
    api.getThreatSummary.mockReset().mockResolvedValue(summary(0))
    api.getSecurityPolicies.mockReset().mockResolvedValue({ policies: [], total: 0 })
  })

  it('loads both certificate lists when the page is opened on that tab', async () => {
    const wrapper = await open('certificates')
    expect(api.getTlsEndpoints).toHaveBeenCalledTimes(1)
    expect(api.getFleetCerts).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain(S.noTLSCertificatesFoundClickUpload)
    expect(wrapper.text()).toContain(S.noCertRecordsYetRun)
  })

  it('loads a tab once when it is clicked, and again when it is clicked while open', async () => {
    const wrapper = await open('overview')
    const tab = wrapper.findAll('[role="tab"]').find((b) => b.text() === S.auditLogs)!
    await tab.trigger('click')
    await flushPromises()
    expect(api.getAuditLogs).toHaveBeenCalledTimes(1)
    await tab.trigger('click')
    await flushPromises()
    expect(api.getAuditLogs).toHaveBeenCalledTimes(2)
  })

  it('does not call certificates that failed to load an empty list', async () => {
    api.getTlsEndpoints.mockRejectedValue(new Error('HTTP 503'))
    api.getFleetCerts.mockRejectedValue(new Error('HTTP 503'))
    const wrapper = await open('certificates')
    expect(wrapper.text()).toContain(S.failedToLoadTlsCertificates)
    expect(wrapper.text()).toContain(S.fleetCertsLoadFailed)
    expect(wrapper.text()).not.toContain(S.noTLSCertificatesFoundClickUpload)
    expect(wrapper.text()).not.toContain(S.noCertRecordsYetRun)
  })

  it('does not call events or policies that failed to load an empty list', async () => {
    api.getSecurityEvents.mockRejectedValue(new Error('HTTP 503'))
    api.getSecurityPolicies.mockRejectedValue(new Error('HTTP 503'))
    const wrapper = await open('threats')
    expect(wrapper.text()).toContain(S.failedToLoadSecurityEvents)
    expect(wrapper.text()).not.toContain(S.noSecurityEventsFound)
    route.params.tab = 'policies'
    await flushPromises()
    expect(wrapper.text()).toContain(S.failedToLoadSecurityPolicies)
    expect(wrapper.text()).not.toContain(S.noSecurityPoliciesConfiguredCreateYour)
  })

  it('keeps the newest threat summary when an older one arrives last', async () => {
    let answerOlder!: (value: unknown) => void
    api.getThreatSummary.mockReturnValueOnce(new Promise((resolve) => { answerOlder = resolve })).mockResolvedValue(summary(41))
    const wrapper = await open('threats')
    await wrapper.findAll('[role="tab"]').find((b) => b.text() === S.threatDetection)!.trigger('click')
    await flushPromises()
    answerOlder(summary(97))
    await flushPromises()
    expect(wrapper.text()).toContain('41')
    expect(wrapper.text()).not.toContain('97')
  })

  it('ignores a fleet request that fails after a newer one succeeded', async () => {
    let failOlder!: (err: Error) => void
    api.getFleetCerts.mockReturnValueOnce(new Promise((_, reject) => { failOlder = reject }))
    const wrapper = await open('certificates')
    await wrapper.findAll('[role="tab"]').find((b) => b.text() === S.tLSCertificates)!.trigger('click')
    await flushPromises()
    expect(api.getFleetCerts).toHaveBeenCalledTimes(2)
    failOlder(new Error('HTTP 503'))
    await flushPromises()
    expect(wrapper.text()).not.toContain(S.fleetCertsLoadFailed)
    expect(wrapper.text()).toContain(S.noCertRecordsYetRun)
  })

  it('does not show the late failure of one tab on another', async () => {
    let failAudit!: (err: Error) => void
    api.getAuditLogs.mockReturnValueOnce(new Promise((_, reject) => { failAudit = reject }))
    const wrapper = await open('audit')
    route.params.tab = 'certificates'
    await flushPromises()
    failAudit(new Error('HTTP 503'))
    await flushPromises()
    expect(wrapper.text()).not.toContain(S.failedToLoadAuditLogs)
    expect(wrapper.text()).toContain(S.noTLSCertificatesFoundClickUpload)
  })

  it('drops the error of the audit log once a later request succeeds', async () => {
    api.getAuditLogs.mockRejectedValueOnce(new Error('HTTP 503'))
    const wrapper = await open('audit')
    expect(wrapper.text()).toContain(S.failedToLoadAuditLogs)
    expect(wrapper.text()).not.toContain(S.noAuditLogsFound)

    await wrapper.find('#audit-category-filter').setValue('security')
    await flushPromises()
    expect(wrapper.text()).not.toContain(S.failedToLoadAuditLogs)
    expect(wrapper.text()).toContain(S.noAuditLogsFound)
  })

  it('words an event type it knows itself, and shows the text of the backend for any other (#17551)', async () => {
    const event = {
      event_id: 'e1', event_type: 'redis_without_password', severity: 'critical', title: 'from the backend',
      description: 'also from the backend', target_node_id: 'db-1', target_resource: 'redis:7001',
      source_user: null, source_ip: '192.0.2.8', timestamp: new Date().toISOString(),
      is_acknowledged: false, is_resolved: false,
    }
    const other = { ...event, event_id: 'e2', event_type: 'port_exposure', title: 'a port is open' }
    api.getSecurityEvents.mockResolvedValue({ events: [event, other], total: 2 })
    const text = (await open('threats')).text()
    expect(text).toContain('Redis on db-1 answers without a password')
    expect(text).toContain('port 7001')
    expect(text).toContain('a port is open')
    expect(text).toContain('IP: 192.0.2.8')
  })

  it('names a known severity in words and shows any other as sent, also one every object inherits (#21933)', async () => {
    const event = {
      event_id: 'e1', event_type: 'port_exposure', severity: 'critical', title: 't', description: 'd',
      target_node_id: null, target_resource: null, source_user: null, source_ip: null,
      timestamp: new Date().toISOString(), is_acknowledged: false, is_resolved: false,
    }
    api.getSecurityEvents.mockResolvedValue({
      events: [event, { ...event, event_id: 'e2', severity: 'constructor' }], total: 2,
    })
    const wrapper = await open('threats')
    const dots = wrapper.findAll('.divide-y [role="img"]')
    expect(dots.map((dot) => dot.attributes('aria-label'))).toEqual(
      [S.critical, 'constructor'].map((severity) => S.severityLabel.replace('{severity}', severity)),
    )
    expect(dots[1].classes()).toContain('bg-autobot-text-tertiary')
  })
})
