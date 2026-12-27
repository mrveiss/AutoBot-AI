// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Renew, rotate and bulk-renew on the certificates tab of the security page (#23971).
 *
 * A new certificate that did not reach its node is not a success: the node still uses the old one.
 * The page then shows the reason the backend gives, and so it does when the backend refuses.
 */

import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { createLogger, isHttpClientError, isHttpError, useToast } from '@autobot/ui'
import type { useSlmApi } from '@/composables/useSlmApi'
import type { TLSBulkRenewResult } from '@/types/api-responses'

const logger = createLogger('CertificateRenewal')
const EXPIRING_WITHIN_DAYS = 30
const GATEWAY_TIMEOUT = 504

type CertificateApi = Pick<
  ReturnType<typeof useSlmApi>,
  'renewTlsCertificate' | 'rotateTlsCertificate' | 'bulkRenewExpiringCertificates'
>
type NewCertificate = { expires_at: string | null; deployed: boolean; deployment_message: string | null }

export function useCertificateRenewal(api: CertificateApi, reload: () => Promise<unknown>) {
  const { t } = useI18n()
  const { showToast } = useToast()
  const renewingCredentialId = ref<string | null>(null)
  const rotatingCredentialId = ref<string | null>(null)
  const bulkRenewing = ref(false)

  function reasonOf(message: string | null | undefined): string {
    return message || t('securityView.noReasonGiven')
  }

  function showResult(result: NewCertificate, doneKey: string) {
    if (!result.deployed) {
      showToast(t('securityView.certificateNotOnNode', { reason: reasonOf(result.deployment_message) }), 'error')
      return
    }
    showToast(t(doneKey, { expiry: result.expires_at || t('securityView.unknownExpiry') }), 'success')
  }

  /** Why a request failed. The detail of a server error is for its log, not for the page. */
  function reasonOfFailure(err: unknown): string {
    // Without an answer (a timeout, a lost connection) the server may still be at work.
    if (!isHttpError(err) || err.status === GATEWAY_TIMEOUT) return t('securityView.mayStillBeRunning')
    return isHttpClientError(err) ? reasonOf(err.detail) : t('securityView.serverError')
  }

  function showFailure(err: unknown, failedKey: string) {
    logger.error('Certificate request failed:', err)
    showToast(t('securityView.failedWithReason', { what: t(failedKey), reason: reasonOfFailure(err) }), 'error')
  }

  async function renewTlsCertificate(credentialId: string) {
    if (!confirm(t('securityView.renewThisCertificateThisWillGenerateA'))) return
    renewingCredentialId.value = credentialId
    try {
      const result = await api.renewTlsCertificate(credentialId, true)
      showResult(result, 'securityView.certificateRenewed')
    } catch (err) {
      showFailure(err, 'securityView.failedToRenewCertificate')
    } finally {
      renewingCredentialId.value = null
      await reload()
    }
  }

  async function rotateTlsCertificate(credentialId: string) {
    if (!confirm(t('securityView.rotateThisCertificateThisWillGenerateA'))) return
    rotatingCredentialId.value = credentialId
    try {
      const result = await api.rotateTlsCertificate(credentialId, true, true)
      showResult(result, 'securityView.certificateRotated')
    } catch (err) {
      showFailure(err, 'securityView.failedToRotateCertificate')
    } finally {
      rotatingCredentialId.value = null
      await reload()
    }
  }

  /** One line for a certificate that was not renewed or did not reach its node; null when all went well. */
  function problemOf(result: TLSBulkRenewResult): string | null {
    if (result.success && result.deployed) return null
    const reason = result.success
      ? t('securityView.certificateNotOnNode', { reason: reasonOf(result.deployment_message) })
      : reasonOf(result.error)
    return t('securityView.nodeAndReason', { node: result.node_id, reason })
  }

  async function bulkRenewExpiring() {
    if (!confirm(t('securityView.renewAllCertificatesExpiringWithin30Days'))) return
    bulkRenewing.value = true
    try {
      const result = await api.bulkRenewExpiringCertificates(EXPIRING_WITHIN_DAYS, true)
      const problems = result.results.map(problemOf).filter((line) => line !== null)
      const counts = t('securityView.bulkRenewalCompleteRenewedFailed', {
        renewed: result.renewed,
        failed: result.failed,
      })
      showToast([counts, ...problems].join('; '), problems.length > 0 ? 'error' : 'success')
    } catch (err) {
      showFailure(err, 'securityView.failedToBulkRenewCertificates')
    } finally {
      bulkRenewing.value = false
      await reload()
    }
  }

  return {
    renewingCredentialId,
    rotatingCredentialId,
    bulkRenewing,
    renewTlsCertificate,
    rotateTlsCertificate,
    bulkRenewExpiring,
  }
}
