// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// A certificate that did not reach its node is not shown as a success, and the reason is shown (#23971).

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'

const showToast = vi.fn()
vi.mock('@autobot/ui', async (original) => ({
  ...(await original<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast }),
}))

import { useCertificateRenewal } from './useCertificateRenewal'

const api = {
  renewTlsCertificate: vi.fn(),
  rotateTlsCertificate: vi.fn(),
  bulkRenewExpiringCertificates: vi.fn(),
}
const reload = vi.fn()

function use(): ReturnType<typeof useCertificateRenewal> {
  let used!: ReturnType<typeof useCertificateRenewal>
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const Host = { setup() { used = useCertificateRenewal(api, reload); return () => null } }
  mount(Host, { global: { plugins: [i18n] } })
  return used
}

const made = (deployed: boolean, message: string | null) => ({
  success: true, message: '', old_credential_id: 'a', new_credential_id: 'b', old_deactivated: deployed,
  expires_at: '2027-01-01', deployed, deployment_message: message,
})

describe('useCertificateRenewal', () => {
  beforeEach(() => {
    vi.stubGlobal('confirm', () => true)
    showToast.mockReset()
    reload.mockReset().mockResolvedValue(undefined)
    Object.values(api).forEach((call) => { call.mockReset() })
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it.each(['renewTlsCertificate', 'rotateTlsCertificate'] as const)('%s reports success once it is on the node', async (action) => {
    api[action].mockResolvedValue(made(true, 'Certificate deployed successfully'))
    await use()[action]('a')
    expect(showToast).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('2027-01-01'), 'success')
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it.each(['renewTlsCertificate', 'rotateTlsCertificate'] as const)('%s says why it is not on the node', async (action) => {
    api[action].mockResolvedValue(made(false, 'Not deployed: it has expired'))
    await use()[action]('a')
    expect(showToast).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('Not deployed: it has expired'), 'error')
  })

  it('shows the reason the server refuses with', async () => {
    api.renewTlsCertificate.mockRejectedValue(new HttpError(409, 'x', { detail: 'made by another CA' }))
    const used = use()
    await used.renewTlsCertificate('a')
    expect(showToast).toHaveBeenCalledExactlyOnceWith(
      `${en.securityView.failedToRenewCertificate}: made by another CA`, 'error',
    )
    expect(used.renewingCredentialId.value).toBeNull()
  })

  it.each([
    [500, en.securityView.serverError],
    [504, en.securityView.mayStillBeRunning],
    [409, en.securityView.noReasonGiven],
  ])('words an answer with status %i and never shows the detail of a server error', async (status, reason) => {
    const details = status >= 500 ? { detail: 'internal text' } : {}
    api.renewTlsCertificate.mockRejectedValue(new HttpError(status, 'x', details))
    await use().renewTlsCertificate('a')
    expect(showToast).toHaveBeenCalledExactlyOnceWith(
      `${en.securityView.failedToRenewCertificate}: ${reason}`, 'error',
    )
  })

  it('warns that the server may still be at work when no answer came, and reloads the list', async () => {
    api.rotateTlsCertificate.mockRejectedValue(new Error('Request timeout after 300000ms'))
    await use().rotateTlsCertificate('a')
    expect(showToast).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining(en.securityView.mayStillBeRunning), 'error',
    )
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('names every node a bulk renewal did not reach, and why', async () => {
    api.bulkRenewExpiringCertificates.mockResolvedValue({
      success: false, message: '', renewed: 2, failed: 1,
      results: [
        { node_id: 'n1', old_credential_id: 'a', success: true, deployed: true },
        { node_id: 'n2', old_credential_id: 'b', success: true, deployed: false, deployment_message: 'nginx refused it' },
        { node_id: 'n3', old_credential_id: 'c', success: false, error: 'made by another CA' },
      ],
    })
    await use().bulkRenewExpiring()
    const [text, type] = showToast.mock.calls[0]
    expect(type).toBe('error')
    expect(text).toMatch(/n2: .*nginx refused it/)
    expect(text).toContain('n3: made by another CA')
    expect(text).not.toContain('n1')
  })

  it('reports a bulk renewal without problems as a success', async () => {
    api.bulkRenewExpiringCertificates.mockResolvedValue({ success: true, message: '', renewed: 0, failed: 0, results: [] })
    await use().bulkRenewExpiring()
    expect(showToast).toHaveBeenCalledExactlyOnceWith(expect.any(String), 'success')
  })

  it('asks first', async () => {
    vi.stubGlobal('confirm', () => false)
    await use().rotateTlsCertificate('a')
    expect(api.rotateTlsCertificate).not.toHaveBeenCalled()
  })
})
