// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// The three tables of the security page on the kit table (#14778): each keeps its columns, its
// actions and its empty text, and a certificate list that did not load is not an empty fleet.

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import type { FleetCert, TLSEndpointResponse } from '@/types/api-responses'
import type { AuditLogResponse } from '@/types/slm'
import SecurityAuditLogTable from './SecurityAuditLogTable.vue'
import FleetCertTable from './FleetCertTable.vue'
import TlsCertificateTable from './TlsCertificateTable.vue'

const S = en.securityView
const global = { plugins: [createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })] }
const CERT = {
  cert_id: 'c1', node_id: 'node-a', subject: 'CN=node-a', not_after: null, status: 'active', days_until_expiry: 12,
} as FleetCert
const ENDPOINT = {
  credential_id: 'k1', hostname: 'node-a', ip_address: 'address-a', name: null, common_name: 'node-a.local',
  is_active: true, days_until_expiry: 0,
} as TLSEndpointResponse
const LOG = {
  log_id: 'l1', timestamp: '2026-12-01T00:00:00Z', username: null, category: 'security', action: 'login',
  resource_type: null, success: false,
} as AuditLogResponse

describe('FleetCertTable', () => {
  const show = (props: { certs: FleetCert[]; loading?: boolean; failed?: boolean }) =>
    mount(FleetCertTable, { props: { loading: false, failed: false, ...props }, global })

  it('shows a certificate with its days left, and asks for a refresh', async () => {
    const w = show({ certs: [CERT] })
    expect(w.findAll('tbody td').map((td) => td.text())).toEqual(['node-a', 'CN=node-a', '—', '12d', 'active'])
    await w.find('button').trigger('click')
    expect(w.emitted('refresh')).toHaveLength(1)
  })

  it('says how to issue certificates when the list is empty', () => {
    expect(show({ certs: [] }).text()).toContain(S.noCertRecordsYetRun)
  })

  it('reports a failed load instead of an empty fleet', () => {
    const w = show({ certs: [], failed: true })
    expect(w.find('[data-testid="fleet-certs-error"]').text()).toContain(S.fleetCertsLoadFailed)
    expect(w.text()).not.toContain(S.noCertRecordsYetRun)
  })
})

describe('TlsCertificateTable', () => {
  const show = (endpoints: TLSEndpointResponse[], renewingId: string | null = null) =>
    mount(TlsCertificateTable, { props: { endpoints, renewingId, rotatingId: null }, global })
  const press = (w: ReturnType<typeof show>, label: string) => w.find(`button[aria-label="${label}"]`)

  it('offers renew, rotate, disable and delete, each named after its host', async () => {
    const w = show([ENDPOINT])
    for (const action of ['Renew', 'Rotate', 'Disable', 'Delete']) {
      await press(w, `${action} certificate for node-a`).trigger('click')
    }
    expect(w.emitted()).toMatchObject({ renew: [['k1']], rotate: [['k1']], toggle: [['k1', true]], remove: [['k1']] })
    expect(w.text()).toContain(S.expired)
  })

  it('blocks a second renewal while the first one runs', () => {
    expect(press(show([ENDPOINT], 'k1'), 'Renew certificate for node-a').attributes('disabled')).toBeDefined()
  })

  it('says that there are no certificates', () => {
    expect(show([]).text()).toContain(S.noTLSCertificatesFoundClickUpload)
  })
})

describe('SecurityAuditLogTable', () => {
  it('shows a failed action, a dash for what is unknown, and the pager it is given', () => {
    const w = mount(SecurityAuditLogTable, { props: { logs: [LOG] }, slots: { footer: '<p class="pager" />' }, global })
    const cells = w.findAll('tbody td').map((td) => td.text())
    expect(cells.slice(1)).toEqual(['-', 'security', 'login', '-', S.failed])
    expect(w.find('.pager').exists()).toBe(true)
  })

  it('says that no audit logs were found', () => {
    expect(mount(SecurityAuditLogTable, { props: { logs: [] }, global }).text()).toContain(S.noAuditLogsFound)
  })
})
