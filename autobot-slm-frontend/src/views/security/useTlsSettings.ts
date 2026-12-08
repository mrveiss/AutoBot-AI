// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useTlsSettings - state and actions of the SecurityView TLS Settings tab (Issue #164).
 * Default service ports come from the generated SSOT table, not literals.
 */

import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useToast, createLogger } from '@autobot/ui'
import { useSlmApi } from '@/composables/useSlmApi'
import { SSOT_TLS_PORT_DEFAULTS } from '@/types/_generated/ssotConstants'

const logger = createLogger('SecurityView')

export interface TlsServiceStatus {
  name: string
  displayName: string
  enabled: boolean
  port: number
  description: string
}

export interface TlsEnableResult {
  success: boolean
  message: string
  details?: string
}

function defaultServices(): TlsServiceStatus[] {
  const { frontend_tls_port, backend_tls_port, redis_tls_port } = SSOT_TLS_PORT_DEFAULTS
  return [
    { name: 'frontend', displayName: 'Frontend (Vue)', enabled: false, port: frontend_tls_port, description: 'Web interface' },
    { name: 'backend', displayName: 'Backend API', enabled: false, port: backend_tls_port, description: 'FastAPI backend' },
    { name: 'redis', displayName: 'Redis', enabled: false, port: redis_tls_port, description: 'Redis data store' },
  ]
}

export function useTlsSettings() {
  const { t } = useI18n()
  const { showToast } = useToast()
  const slmApi = useSlmApi()

  const services = ref<TlsServiceStatus[]>(defaultServices())
  const selected = ref<string[]>(['frontend', 'backend', 'redis'])
  const deployCertsFirst = ref(true)
  const enabling = ref(false)
  const result = ref<TlsEnableResult | null>(null)

  function toggleService(serviceName: string) {
    const index = selected.value.indexOf(serviceName)
    if (index === -1) {
      selected.value.push(serviceName)
    } else {
      selected.value.splice(index, 1)
    }
  }

  function markEnabled() {
    selected.value.forEach(serviceName => {
      const service = services.value.find(s => s.name === serviceName)
      if (service) {
        service.enabled = true
      }
    })
  }

  function confirmEnable(): boolean {
    if (selected.value.length === 0) {
      showToast(t('securityView.pleaseSelectAtLeastOneServiceTo'), 'warning')
      return false
    }
    return confirm(t('securityView.confirmEnableTls', { services: selected.value.join(', ') }))
  }

  async function enableOnSelected() {
    if (!confirmEnable()) return
    enabling.value = true
    result.value = null
    try {
      const response = await slmApi.enableTlsOnServices(selected.value, deployCertsFirst.value)
      result.value = {
        success: response.success,
        message: response.message,
        details: response.results.enable_tls?.stdout || '',
      }
      if (response.success) markEnabled()
      logger.info('TLS enablement result:', response)
    } catch (err) {
      logger.error('Failed to enable TLS:', err)
      result.value = {
        success: false,
        message: err instanceof Error ? err.message : t('securityView.failedToEnableTls'),
      }
    } finally {
      enabling.value = false
    }
  }

  return { services, selected, deployCertsFirst, enabling, result, toggleService, enableOnSelected }
}
