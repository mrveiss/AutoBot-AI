<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * SecurityView - Security analytics and policy management
 *
 * Issue #754: Added role="tablist"/role="tab"/aria-selected on tab nav,
 * role="alert" on error messages, role="status" on loading,
 * scope="col" on all table headers, role="img" with aria-label on
 * severity dots, aria-label on filter selects, role="dialog" with
 * aria-modal/aria-labelledby on upload modal, @keydown.escape on modal,
 * aria-hidden on decorative icons, accessible button labels.
 */

import { formatFleetDate } from '@/composables/useTimezone'
import { ref, onMounted, computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSlmApi } from '@/composables/useSlmApi'
import { BaseAlert, BaseModal, usePagination, BasePagination, useToast, createLogger } from '@autobot/ui'
import type { TLSEndpointResponse, FleetCert } from '@/types/api-responses'
import { formatCompactRelativeTime } from '@/utils/dateUtils'
import config from '@/config/ssot-config'
import { useI18n } from 'vue-i18n'
import type {
  SecurityEventResponse,
  SecurityOverviewResponse,
  AuditLogResponse,
  ThreatSummary as ThreatSummaryType,
  SecurityPolicyResponse,
} from '@/types/slm'

const { t } = useI18n()
const { showToast } = useToast()
const logger = createLogger('SecurityView')
const slmApi = useSlmApi()
const route = useRoute()
const router = useRouter()

// Type aliases using shared security response interfaces (Issue #3184)
type SecurityEvent = SecurityEventResponse
type AuditLog = AuditLogResponse
type SecurityPolicy = SecurityPolicyResponse
type SecurityOverview = SecurityOverviewResponse
type ThreatSummary = ThreatSummaryType

// Active tab — route-based
type SecurityTab = 'overview' | 'tls-settings' | 'certificates' | 'audit' | 'threats' | 'policies'
const validSecurityTabs: SecurityTab[] = ['overview', 'tls-settings', 'certificates', 'audit', 'threats', 'policies']
function resolveSecurityTab(param: unknown): SecurityTab {
  return validSecurityTabs.includes(param as SecurityTab) ? (param as SecurityTab) : 'overview'
}
const activeTab = computed(() => resolveSecurityTab(route.params.tab))
function navigateToTab(tab: string): void {
  router.push({ name: 'security', params: { tab } })
}
const loading = ref(false)
const error = ref<string | null>(null)

// Data
const overview = ref<SecurityOverview | null>(null)
const auditLogs = ref<AuditLog[]>([])
const auditLogsTotal = ref(0)
const securityEvents = ref<SecurityEvent[]>([])
const eventsTotal = ref(0)
const threatSummary = ref<ThreatSummary | null>(null)
const policies = ref<SecurityPolicy[]>([])
const policiesTotal = ref(0)

// Fleet cert expiry data (Issue #926 Phase 7)
const fleetCerts = ref<FleetCert[]>([])
const fleetCertsLoading = ref(false)

// TLS Certificates Data (Issue #725)
const tlsEndpoints = ref<TLSEndpointResponse[]>([])
const tlsEndpointsTotal = ref(0)
const tlsExpiringSoon = ref(0)
const showUploadModal = ref(false)
const selectedNodeId = ref('')
const uploadForm = ref({
  name: '',
  ca_cert: '',
  server_cert: '',
  server_key: '',
})

// Pagination — one usePagination instance per data set (server-side, reactive
// total). Each list owns its own page state so navigating one list no longer
// moves the others (a single shared currentPage previously drove all three). #12044
const PER_PAGE = 50

const {
  currentPage: auditPage,
  totalPages: auditTotalPages,
  itemsPerPage: auditPerPage,
  goToPage: auditGoTo,
} = usePagination<AuditLog>(auditLogs, {
  itemsPerPage: PER_PAGE,
  serverTotalItems: auditLogsTotal,
  onPageChange: () => fetchAuditLogs(),
})

const {
  currentPage: eventsPage,
  totalPages: eventsTotalPages,
  itemsPerPage: eventsPerPage,
  goToPage: eventsGoTo,
} = usePagination<SecurityEvent>(securityEvents, {
  itemsPerPage: PER_PAGE,
  serverTotalItems: eventsTotal,
  onPageChange: () => fetchSecurityEvents(),
})

const {
  currentPage: policiesPage,
  totalPages: policiesTotalPages,
  itemsPerPage: policiesPerPage,
  goToPage: policiesGoTo,
} = usePagination<SecurityPolicy>(policies, {
  itemsPerPage: PER_PAGE,
  serverTotalItems: policiesTotal,
  onPageChange: () => fetchPolicies(),
})

// Filters
const auditCategoryFilter = ref('')
const eventSeverityFilter = ref('')

const tabs = [
  { id: 'overview', name: 'Security Overview' },
  { id: 'tls-settings', name: 'TLS Settings' },  // Issue #164
  { id: 'certificates', name: 'TLS Certificates' },
  { id: 'audit', name: 'Audit Logs' },
  { id: 'threats', name: 'Threat Detection' },
  { id: 'policies', name: 'Security Policies' },
]

// TLS Settings State (Issue #164)
interface TLSServiceStatus {
  name: string
  displayName: string
  enabled: boolean
  port: number
  description: string
}

const tlsServices = ref<TLSServiceStatus[]>([
  { name: 'frontend', displayName: 'Frontend (Vue)', enabled: false, port: 443, description: 'Web interface' },
  { name: 'backend', displayName: 'Backend API', enabled: false, port: 8443, description: 'FastAPI backend' },
  { name: 'redis', displayName: 'Redis', enabled: false, port: 6380, description: 'Redis data store' },
])
const selectedTlsServices = ref<string[]>(['frontend', 'backend', 'redis'])
const deployCertsFirst = ref(true)
const tlsEnabling = ref(false)
const tlsEnableResult = ref<{
  success: boolean
  message: string
  details?: string
} | null>(null)

const severityColors: Record<string, string> = {
  low: 'bg-autobot-primary',
  medium: 'bg-autobot-dot-warn',
  high: 'bg-autobot-primary',
  critical: 'bg-autobot-dot-bad',
}

// A known severity reads in the UI language in labels; an unknown one shows as sent.
const severityName = (severity: string) => (severity in severityColors ? t(`securityView.${severity}`) : severity)

// API calls
async function fetchOverview() {
  try {
    loading.value = true
    const response = await slmApi.getSecurityOverview()
    overview.value = response
    logger.info('Security overview loaded')
  } catch (err) {
    logger.error('Failed to fetch security overview:', err)
    error.value = t('securityView.failedToLoadSecurityOverview')
  } finally {
    loading.value = false
  }
}

async function fetchAuditLogs() {
  try {
    loading.value = true
    const response = await slmApi.getAuditLogs(
      auditPage.value,
      auditPerPage.value,
      auditCategoryFilter.value || undefined
    )
    auditLogs.value = response.logs
    auditLogsTotal.value = response.total
    logger.info('Audit logs loaded:', response.total)
  } catch (err) {
    logger.error('Failed to fetch audit logs:', err)
    error.value = t('securityView.failedToLoadAuditLogs')
  } finally {
    loading.value = false
  }
}

async function fetchSecurityEvents() {
  try {
    loading.value = true
    const response = await slmApi.getSecurityEvents(
      eventsPage.value,
      eventsPerPage.value,
      eventSeverityFilter.value || undefined
    )
    securityEvents.value = response.events
    eventsTotal.value = response.total
    logger.info('Security events loaded:', response.total)
  } catch (err) {
    logger.error('Failed to fetch security events:', err)
    error.value = t('securityView.failedToLoadSecurityEvents')
  } finally {
    loading.value = false
  }
}

function onAuditCategoryChange() {
  auditPage.value = 1
  fetchAuditLogs()
}

function onEventSeverityChange() {
  eventsPage.value = 1
  fetchSecurityEvents()
}

async function fetchThreatSummary() {
  try {
    const response = await slmApi.getThreatSummary(24)
    threatSummary.value = response
    logger.info('Threat summary loaded')
  } catch (err) {
    logger.error('Failed to fetch threat summary:', err)
  }
}

async function fetchPolicies() {
  try {
    loading.value = true
    const response = await slmApi.getSecurityPolicies(
      policiesPage.value,
      policiesPerPage.value
    )
    policies.value = response.policies
    policiesTotal.value = response.total
    logger.info('Security policies loaded:', response.total)
  } catch (err) {
    logger.error('Failed to fetch security policies:', err)
    error.value = t('securityView.failedToLoadSecurityPolicies')
  } finally {
    loading.value = false
  }
}

// Fleet cert expiry (Issue #926 Phase 7)
async function fetchFleetCerts() {
  fleetCertsLoading.value = true
  try {
    const data = await slmApi.getFleetCerts()
    fleetCerts.value = data
  } catch (err) {
    logger.error('Failed to fetch fleet cert expiry:', err)
  } finally {
    fleetCertsLoading.value = false
  }
}

function certExpiryBadge(days: number | null): { text: string; cls: string } {
  if (days === null) return { text: 'Unknown', cls: 'bg-autobot-bg-tertiary text-autobot-text-secondary' }
  if (days <= 0) return { text: 'Expired', cls: 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg' }
  if (days <= 14) return { text: `${days}d`, cls: 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg' }
  if (days <= 30) return { text: `${days}d`, cls: 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg' }
  return { text: `${days}d`, cls: 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg' }
}

// TLS Certificates functions (Issue #725)
async function fetchTlsEndpoints() {
  try {
    loading.value = true
    const response = await slmApi.getTlsEndpoints(true)
    tlsEndpoints.value = response.endpoints
    tlsEndpointsTotal.value = response.total
    tlsExpiringSoon.value = response.expiring_soon
    logger.info('TLS endpoints loaded:', response.total)
  } catch (err) {
    logger.error('Failed to fetch TLS endpoints:', err)
    error.value = t('securityView.failedToLoadTlsCertificates')
  } finally {
    loading.value = false
  }
}

async function deleteTlsCertificate(credentialId: string) {
  if (!confirm(t('securityView.areYouSureYouWantToDelete'))) {
    return
  }

  try {
    await slmApi.deleteTlsCredential(credentialId)
    await fetchTlsEndpoints()
    logger.info('TLS certificate deleted:', credentialId)
  } catch (err) {
    logger.error('Failed to delete TLS certificate:', err)
    showToast(t('securityView.failedToDeleteCertificate'), 'error')
  }
}

async function toggleTlsCertificateActive(credentialId: string, currentlyActive: boolean) {
  try {
    await slmApi.updateTlsCredential(credentialId, { is_active: !currentlyActive })
    await fetchTlsEndpoints()
    logger.info('TLS certificate toggled:', credentialId)
  } catch (err) {
    logger.error('Failed to toggle TLS certificate:', err)
  }
}

const renewingCredentialId = ref<string | null>(null)
const rotatingCredentialId = ref<string | null>(null)
const bulkRenewing = ref(false)

async function renewTlsCertificate(credentialId: string) {
  if (!confirm(t('securityView.renewThisCertificateThisWillGenerateA'))) {
    return
  }

  renewingCredentialId.value = credentialId
  try {
    const result = await slmApi.renewTlsCertificate(credentialId, true)
    await fetchTlsEndpoints()
    logger.info('TLS certificate renewed:', result)
    showToast(t('securityView.certificateRenewed', { expiry: result.expires_at || t('securityView.unknownExpiry') }), 'success')
  } catch (err) {
    logger.error('Failed to renew TLS certificate:', err)
    showToast(t('securityView.failedToRenewCertificate'), 'error')
  } finally {
    renewingCredentialId.value = null
  }
}

async function rotateTlsCertificate(credentialId: string) {
  if (!confirm(t('securityView.rotateThisCertificateThisWillGenerateA'))) {
    return
  }

  rotatingCredentialId.value = credentialId
  try {
    const result = await slmApi.rotateTlsCertificate(credentialId, true, true)
    await fetchTlsEndpoints()
    logger.info('TLS certificate rotated:', result)
    showToast(t('securityView.certificateRotated', { expiry: result.expires_at || t('securityView.unknownExpiry') }), 'success')
  } catch (err) {
    logger.error('Failed to rotate TLS certificate:', err)
    showToast(t('securityView.failedToRotateCertificate'), 'error')
  } finally {
    rotatingCredentialId.value = null
  }
}

async function bulkRenewExpiring() {
  if (!confirm(t('securityView.renewAllCertificatesExpiringWithin30Days'))) {
    return
  }

  bulkRenewing.value = true
  try {
    const result = await slmApi.bulkRenewExpiringCertificates(30, true)
    await fetchTlsEndpoints()
    logger.info('Bulk renewal completed:', result)
    showToast(t('securityView.bulkRenewalCompleteRenewedFailed', { renewed: result.renewed, failed: result.failed }), 'warning')
  } catch (err) {
    logger.error('Failed to bulk renew certificates:', err)
    showToast(t('securityView.failedToBulkRenewCertificates'), 'error')
  } finally {
    bulkRenewing.value = false
  }
}

function openUploadModal() {
  uploadForm.value = { name: '', ca_cert: '', server_cert: '', server_key: '' }
  selectedNodeId.value = ''
  showUploadModal.value = true
}

async function uploadTlsCertificate() {
  if (!selectedNodeId.value) {
    showToast(t('securityView.pleaseSelectANode'), 'warning')
    return
  }
  if (!uploadForm.value.ca_cert || !uploadForm.value.server_cert || !uploadForm.value.server_key) {
    showToast(t('securityView.pleaseProvideAllCertificateFiles'), 'warning')
    return
  }

  try {
    await slmApi.createTlsCredential(selectedNodeId.value, uploadForm.value)
    showUploadModal.value = false
    await fetchTlsEndpoints()
    logger.info('TLS certificate uploaded for node:', selectedNodeId.value)
  } catch (err) {
    logger.error('Failed to upload TLS certificate:', err)
    showToast(t('securityView.failedToUploadCertificate'), 'error')
  }
}

// `days_until_expiry` is nullable AND optional in the contract
// (TLSEndpointResponse, tls.py:282) — accept both absent and null.
function formatExpiryStatus(daysUntil: number | null | undefined): { text: string; class: string } {
  if (daysUntil == null) return { text: 'Unknown', class: 'bg-autobot-bg-tertiary text-autobot-text-secondary' }
  if (daysUntil <= 0) return { text: 'Expired', class: 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg' }
  if (daysUntil <= 7) return { text: `${daysUntil}d`, class: 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg' }
  if (daysUntil <= 30) return { text: `${daysUntil}d`, class: 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg' }
  if (daysUntil <= 90) return { text: `${daysUntil}d`, class: 'bg-autobot-pill-info-bg text-autobot-text-primary' }
  return { text: `${daysUntil}d`, class: 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg' }
}

async function acknowledgeEvent(eventId: string) {
  try {
    await slmApi.acknowledgeSecurityEvent(eventId)
    await fetchSecurityEvents()
    await fetchOverview()
    logger.info('Event acknowledged:', eventId)
  } catch (err) {
    logger.error('Failed to acknowledge event:', err)
  }
}

async function resolveEvent(eventId: string) {
  const notes = prompt('Enter resolution notes:')
  if (!notes) return

  try {
    await slmApi.resolveSecurityEvent(eventId, { resolution_notes: notes })
    await fetchSecurityEvents()
    await fetchOverview()
    logger.info('Event resolved:', eventId)
  } catch (err) {
    logger.error('Failed to resolve event:', err)
  }
}

async function togglePolicyEnforcement(policyId: string, currentlyEnforced: boolean) {
  try {
    if (currentlyEnforced) {
      await slmApi.deactivateSecurityPolicy(policyId)
    } else {
      await slmApi.activateSecurityPolicy(policyId)
    }
    await fetchPolicies()
    logger.info('Policy enforcement toggled:', policyId)
  } catch (err) {
    logger.error('Failed to toggle policy:', err)
  }
}

// TLS Settings functions (Issue #164)
function toggleTlsService(serviceName: string) {
  const index = selectedTlsServices.value.indexOf(serviceName)
  if (index === -1) {
    selectedTlsServices.value.push(serviceName)
  } else {
    selectedTlsServices.value.splice(index, 1)
  }
}

async function enableTlsOnSelectedServices() {
  if (selectedTlsServices.value.length === 0) {
    showToast(t('securityView.pleaseSelectAtLeastOneServiceTo'), 'warning')
    return
  }

  if (!confirm(t('securityView.confirmEnableTls', { services: selectedTlsServices.value.join(', ') }))) {
    return
  }

  tlsEnabling.value = true
  tlsEnableResult.value = null

  try {
    const result = await slmApi.enableTlsOnServices(
      selectedTlsServices.value,
      deployCertsFirst.value
    )

    tlsEnableResult.value = {
      success: result.success,
      message: result.message,
      details: result.results.enable_tls?.stdout || ''
    }

    if (result.success) {
      // Update local state to reflect enabled services
      selectedTlsServices.value.forEach(serviceName => {
        const service = tlsServices.value.find(s => s.name === serviceName)
        if (service) {
          service.enabled = true
        }
      })
    }

    logger.info('TLS enablement result:', result)
  } catch (err) {
    logger.error('Failed to enable TLS:', err)
    tlsEnableResult.value = {
      success: false,
      message: err instanceof Error ? err.message : t('securityView.failedToEnableTls')
    }
  } finally {
    tlsEnabling.value = false
  }
}

// Watch tab changes
function onTabChange(tabId: string) {
  navigateToTab(tabId)
  auditPage.value = 1
  eventsPage.value = 1
  policiesPage.value = 1
  error.value = null

  switch (tabId) {
    case 'overview':
      fetchOverview()
      break
    case 'tls-settings':
      // TLS Settings tab - no API call needed, state is local
      break
    case 'certificates':
      fetchTlsEndpoints()
      fetchFleetCerts()
      break
    case 'audit':
      fetchAuditLogs()
      break
    case 'threats':
      fetchSecurityEvents()
      fetchThreatSummary()
      break
    case 'policies':
      fetchPolicies()
      break
  }
}

// Initial load
onMounted(() => {
  fetchOverview()
})

// Computed
const scoreColor = computed(() => {
  if (!overview.value) return 'text-autobot-text-tertiary'
  const score = overview.value.security_score
  if (score >= 90) return 'text-autobot-success'
  if (score >= 70) return 'text-autobot-warning'
  return 'text-autobot-error'
})
</script>

<template>
  <div class="p-6">
    <!-- Header -->
    <div class="mb-6">
      <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('securityView.securityAnalytics') }}</h1>
      <p class="text-sm text-autobot-text-tertiary mt-1">
        {{ $t('securityView.monitorSecurityEventsAnd') }}
      </p>
    </div>

    <!-- Error Alert -->
    <div v-if="error" class="mb-4 p-4 bg-autobot-error-bg border border-autobot-error-light rounded-lg" role="alert">
      <p class="text-autobot-error-hover">{{ error }}</p>
    </div>

    <!-- Tab Navigation -->
    <div class="border-b border-autobot-border mb-6">
      <nav class="flex gap-4" role="tablist" :aria-label="$t('securityView.securitySections')">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          @click="onTabChange(tab.id)"
          role="tab"
          :aria-selected="activeTab === tab.id"
          :aria-current="activeTab === tab.id ? 'page' : undefined"
          :class="[
            'px-1 py-3 text-sm font-medium border-b-2 transition-colors',
            activeTab === tab.id
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          {{ tab.name }}
        </button>
      </nav>
    </div>

    <!-- Loading -->
    <div v-if="loading" class="flex justify-center py-12" role="status" :aria-label="$t('securityView.loadingSecurityData')">
      <div class="animate-spin rounded-full h-8 w-8 border-b-2 border-autobot-primary" aria-hidden="true"></div>
    </div>

    <!-- Security Overview -->
    <div v-else-if="activeTab === 'overview'" role="tabpanel" :aria-label="$t('securityView.securityOverview')">
      <template v-if="overview">
        <!-- Security Score -->
        <div class="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
          <div class="card p-4">
            <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.securityScore') }}</div>
            <div :class="['text-3xl font-bold', scoreColor]">{{ overview.security_score }}%</div>
          </div>
          <div class="card p-4">
            <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.activeThreats') }}</div>
            <div :class="['text-3xl font-bold', overview.active_threats > 0 ? 'text-autobot-error' : 'text-autobot-text-primary']">
              {{ overview.active_threats }}
            </div>
          </div>
          <div class="card p-4">
            <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.failedLogins24h') }}</div>
            <div :class="['text-3xl font-bold', overview.failed_logins_24h > 5 ? 'text-autobot-warning' : 'text-autobot-text-primary']">
              {{ overview.failed_logins_24h }}
            </div>
          </div>
          <div class="card p-4">
            <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.policyViolations') }}</div>
            <div :class="['text-3xl font-bold', overview.policy_violations > 0 ? 'text-autobot-warning' : 'text-autobot-text-primary']">
              {{ overview.policy_violations }}
            </div>
          </div>
        </div>

        <!-- Recent Events -->
        <div class="card">
          <div class="px-6 py-4 border-b border-autobot-border">
            <h2 class="text-lg font-semibold">{{ $t('securityView.recentSecurityEvents') }}</h2>
          </div>
          <div v-if="!overview.recent_events?.length" class="p-6 text-center text-autobot-text-tertiary">
            {{ $t('securityView.noRecentSecurityEvents') }}
          </div>
          <div v-else class="divide-y divide-autobot-border">
            <div
              v-for="event in overview.recent_events ?? []"
              :key="event.event_id"
              class="px-6 py-4 flex items-center justify-between"
            >
              <div class="flex items-center gap-3">
                <div
                  :class="['w-2 h-2 rounded-full', severityColors[event.severity] || 'bg-autobot-text-tertiary']"
                  role="img"
                  :aria-label="$t('securityView.severityLabel', { severity: severityName(event.severity) })"
                ></div>
                <div>
                  <div class="text-sm font-medium text-autobot-text-primary">{{ event.title }}</div>
                  <div class="text-xs text-autobot-text-tertiary">
                    {{ event.source_user ? `User: ${event.source_user}` : '' }}
                    {{ event.source_ip ? ` | IP: ${event.source_ip}` : '' }}
                  </div>
                </div>
              </div>
              <div class="text-xs text-autobot-text-tertiary">{{ formatCompactRelativeTime(event.timestamp) }}</div>
            </div>
          </div>
        </div>
      </template>
    </div>

    <!-- TLS Settings (Issue #164) -->
    <div v-else-if="activeTab === 'tls-settings'" role="tabpanel" :aria-label="$t('securityView.tLSSettings')">
      <!-- Header -->
      <div class="mb-6">
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('securityView.tLSHTTPSConfiguration') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mt-1">{{ $t('securityView.enableTLSEncryptionForAutoBotServices') }}</p>
      </div>

      <!-- Result Alert -->
      <div
        v-if="tlsEnableResult"
        :class="['mb-6 p-4 rounded-lg border', tlsEnableResult.success ? 'bg-autobot-success-bg border-autobot-success-light' : 'bg-autobot-error-bg border-autobot-error-light']"
        :role="tlsEnableResult.success ? 'status' : 'alert'"
      >
        <div class="flex items-start gap-3">
          <svg v-if="tlsEnableResult.success" class="w-5 h-5 text-autobot-success mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <svg v-else class="w-5 h-5 text-autobot-error mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <div>
            <p :class="tlsEnableResult.success ? 'text-autobot-success-hover' : 'text-autobot-error-hover'">
              {{ tlsEnableResult.message }}
            </p>
            <details v-if="tlsEnableResult.details" class="mt-2">
              <summary class="text-sm text-autobot-text-secondary cursor-pointer">{{ $t('securityView.showDetails') }}</summary>
              <pre class="mt-2 text-xs bg-autobot-bg-secondary p-3 rounded-sm border overflow-x-auto max-h-48">{{ tlsEnableResult.details }}</pre>
            </details>
          </div>
          <button @click="tlsEnableResult = null" class="ml-auto text-autobot-text-tertiary hover:text-autobot-text-secondary" :aria-label="$t('securityView.dismissTLSResult')">
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </div>

      <!-- Services Selection -->
      <div class="card mb-6">
        <div class="px-6 py-4 border-b border-autobot-border">
          <h3 class="text-base font-semibold">{{ $t('securityView.selectServicesToEnableTLS') }}</h3>
        </div>
        <div class="p-6">
          <div class="space-y-4" role="group" :aria-label="$t('securityView.tLSServiceSelection')">
            <div
              v-for="service in tlsServices"
              :key="service.name"
              class="flex items-center justify-between p-4 rounded-lg border hover:bg-autobot-bg-hover cursor-pointer"
              :class="selectedTlsServices.includes(service.name) ? 'border-autobot-primary-light bg-autobot-primary-bg' : 'border-autobot-border'"
              @click="toggleTlsService(service.name)"
            >
              <div class="flex items-center gap-4">
                <input
                  type="checkbox"
                  :checked="selectedTlsServices.includes(service.name)"
                  class="h-5 w-5 text-autobot-primary rounded-sm border-autobot-border-strong focus:ring-autobot-primary"
                  :aria-label="$t('securityView.enableTlsForService', { name: service.displayName })"
                  @click.stop
                  @change="toggleTlsService(service.name)"
                />
                <div>
                  <div class="flex items-center gap-2">
                    <span class="font-medium text-autobot-text-primary">{{ service.displayName }}</span>
                    <span
                      :class="[
                        'px-2 py-0.5 rounded-full text-xs',
                        service.enabled ? 'bg-autobot-success-bg text-autobot-success-hover' : 'bg-autobot-bg-tertiary text-autobot-text-secondary'
                      ]"
                    >
                      {{ service.enabled ? $t('securityView.tLSEnabled') : $t('securityView.hTTP') }}
                    </span>
                  </div>
                  <p class="text-sm text-autobot-text-tertiary mt-0.5">{{ service.description }}</p>
                </div>
              </div>
              <div class="text-right">
                <div class="text-sm font-mono text-autobot-text-secondary">{{ $t('securityView.portValue0', { value0: service.port }) }}</div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Options -->
      <div class="card mb-6">
        <div class="px-6 py-4 border-b border-autobot-border">
          <h3 class="text-base font-semibold">{{ $t('securityView.options') }}</h3>
        </div>
        <div class="p-6">
          <label class="flex items-center gap-3 cursor-pointer">
            <input
              v-model="deployCertsFirst"
              type="checkbox"
              class="h-5 w-5 text-autobot-primary rounded-sm border-autobot-border-strong focus:ring-autobot-primary"
            />
            <div>
              <span class="font-medium text-autobot-text-primary">{{ $t('securityView.deployCertificatesFirst') }}</span>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('securityView.distributeTLSCertificatesToNodesBefore') }}</p>
            </div>
          </label>
        </div>
      </div>

      <!-- Action Button -->
      <div class="flex justify-end">
        <button
          @click="enableTlsOnSelectedServices"
          :disabled="tlsEnabling || selectedTlsServices.length === 0"
          :class="[
            'px-6 py-3 rounded-lg font-medium text-autobot-text-on-primary transition-colors flex items-center gap-2',
            tlsEnabling || selectedTlsServices.length === 0
              ? 'bg-autobot-dot-idle cursor-not-allowed'
              : 'bg-autobot-primary hover:bg-autobot-primary-hover'
          ]"
        >
          <svg v-if="tlsEnabling" class="animate-spin h-5 w-5" fill="none" viewBox="0 0 24 24" aria-hidden="true">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
          </svg>
          <svg v-else class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z" />
          </svg>
          {{ tlsEnabling ? $t('securityView.enablingTLS') : `Enable TLS on ${selectedTlsServices.length} Service${selectedTlsServices.length !== 1 ? 's' : ''}` }}
        </button>
      </div>

      <!-- Help Section -->
      <BaseAlert variant="info" class="mt-8" :title="$t('securityView.whatHappensWhenYouEnableTLS')">
        <ul class="list-disc list-inside space-y-1">
          <li>{{ $t('securityView.tLSCertificatesAreDeployedToThe') }}</li>
          <li>{{ $t('securityView.serviceConfigurationsAreUpdatedToUse') }}</li>
          <li>{{ $t('securityView.servicesAreRestartedToApplyThe') }}</li>
          <li>{{ $t('securityView.frontendAccessibleAt', { port: config.port.tlsFrontend }) }}</li>
          <li>{{ $t('securityView.backendAccessibleAt', { port: config.port.tlsBackend }) }}</li>
          <li>{{ $t('securityView.redisWillAcceptTLSConnectionsOn', { value0: config.port.tlsRedis }) }}</li>
        </ul>
      </BaseAlert>
    </div>

    <!-- TLS Certificates (Issue #725) -->
    <div v-else-if="activeTab === 'certificates'" role="tabpanel" :aria-label="$t('securityView.tLSCertificates')">

      <!-- Fleet Cert Expiry Panel (Issue #926 Phase 7) -->
      <div class="card mb-6">
        <div class="px-4 pt-4 pb-2 flex items-center justify-between">
          <h3 class="font-semibold text-autobot-text-primary">{{ $t('securityView.fleetDeployedCertExpiry') }}</h3>
          <button
            class="btn btn-sm btn-secondary"
            :disabled="fleetCertsLoading"
            @click="fetchFleetCerts"
            :aria-label="$t('securityView.refreshFleetCertExpiry')"
          >
            {{ fleetCertsLoading ? $t('securityView.loading') : $t('securityView.refresh') }}
          </button>
        </div>
        <div v-if="fleetCerts.length === 0 && !fleetCertsLoading" class="p-4 text-sm text-autobot-text-tertiary">{{ $t('securityView.noCertRecordsYetRun') }}<code class="text-xs bg-autobot-bg-tertiary px-1 rounded-sm">setup-internal-ca.yml</code>{{ $t('securityView.toIssueCASignedCertsAnd') }}</div>
        <table v-else class="min-w-full divide-y divide-autobot-border text-sm">
          <thead class="bg-autobot-bg-secondary">
            <tr>
              <th scope="col" class="px-4 py-2 text-left font-medium text-autobot-text-tertiary">{{ $t('securityView.node') }}</th>
              <th scope="col" class="px-4 py-2 text-left font-medium text-autobot-text-tertiary">{{ $t('securityView.subject') }}</th>
              <th scope="col" class="px-4 py-2 text-left font-medium text-autobot-text-tertiary">{{ $t('securityView.expires') }}</th>
              <th scope="col" class="px-4 py-2 text-left font-medium text-autobot-text-tertiary">{{ $t('securityView.daysLeft') }}</th>
              <th scope="col" class="px-4 py-2 text-left font-medium text-autobot-text-tertiary">{{ $t('securityView.status') }}</th>
            </tr>
          </thead>
          <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border-subtle">
            <tr v-for="cert in fleetCerts" :key="cert.cert_id">
              <td class="px-4 py-2 font-mono text-xs">{{ cert.node_id }}</td>
              <td class="px-4 py-2 text-autobot-text-secondary truncate max-w-xs">{{ cert.subject || '—' }}</td>
              <td class="px-4 py-2 text-autobot-text-secondary">{{ cert.not_after ? formatFleetDate(cert.not_after) : '—' }}</td>
              <td class="px-4 py-2">
                <span
                  :class="['px-2 py-0.5 rounded-sm text-xs font-medium', certExpiryBadge(cert.days_until_expiry).cls]"
                >
                  {{ certExpiryBadge(cert.days_until_expiry).text }}
                </span>
              </td>
              <td class="px-4 py-2">
                <span
                  :class="[
                    'px-2 py-0.5 rounded-sm text-xs font-medium',
                    cert.status === 'active' ? 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg' :
                    cert.status === 'expired' ? 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg' :
                    'bg-autobot-bg-tertiary text-autobot-text-secondary'
                  ]"
                >
                  {{ cert.status }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Summary Cards -->
      <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.totalCertificates') }}</div>
          <div class="text-3xl font-bold text-autobot-text-primary">{{ tlsEndpointsTotal }}</div>
        </div>
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.active') }}</div>
          <div class="text-3xl font-bold text-autobot-success">
            {{ tlsEndpoints.filter(e => e.is_active).length }}
          </div>
        </div>
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.expiringSoon30d') }}</div>
          <div :class="['text-3xl font-bold', tlsExpiringSoon > 0 ? 'text-autobot-warning' : 'text-autobot-text-primary']">
            {{ tlsExpiringSoon }}
          </div>
        </div>
      </div>

      <!-- Actions -->
      <div class="mb-4 flex justify-end gap-3">
        <button
          v-if="tlsExpiringSoon > 0"
          @click="bulkRenewExpiring"
          :disabled="bulkRenewing"
          class="btn btn-secondary"
        >
          {{ bulkRenewing ? $t('securityView.renewing') : `Renew Expiring (${tlsExpiringSoon})` }}
        </button>
        <button
          @click="openUploadModal"
          class="btn btn-primary"
        >{{ $t('securityView.uploadCertificate') }}</button>
      </div>

      <!-- Certificates Table -->
      <div class="card overflow-hidden">
        <div v-if="tlsEndpoints.length === 0" class="p-6 text-center text-autobot-text-tertiary">{{ $t('securityView.noTLSCertificatesFoundClickUpload') }}</div>
        <table v-else class="min-w-full divide-y divide-autobot-border">
          <thead class="bg-autobot-bg-secondary">
            <tr>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.node') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.name') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.commonName') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.expiry') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.status') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.actions') }}</th>
            </tr>
          </thead>
          <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border">
            <tr v-for="endpoint in tlsEndpoints" :key="endpoint.credential_id">
              <td class="px-6 py-4 whitespace-nowrap">
                <div class="text-sm font-medium text-autobot-text-primary">{{ endpoint.hostname }}</div>
                <div class="text-xs text-autobot-text-tertiary">{{ endpoint.ip_address }}</div>
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-primary">
                {{ endpoint.name || '-' }}
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary font-mono">
                {{ endpoint.common_name || '-' }}
              </td>
              <td class="px-6 py-4 whitespace-nowrap">
                <span
                  :class="[
                    'px-2 py-1 rounded-sm text-xs font-medium',
                    formatExpiryStatus(endpoint.days_until_expiry).class
                  ]"
                >
                  {{ formatExpiryStatus(endpoint.days_until_expiry).text }}
                </span>
              </td>
              <td class="px-6 py-4 whitespace-nowrap">
                <span
                  :class="[
                    'px-2 py-1 rounded-full text-xs',
                    endpoint.is_active ? 'bg-autobot-success-bg text-autobot-success-hover' : 'bg-autobot-bg-tertiary text-autobot-text-secondary'
                  ]"
                >
                  {{ endpoint.is_active ? $t('securityView.active') : $t('securityView.inactive') }}
                </span>
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm">
                <div class="flex gap-2 flex-wrap">
                  <button
                    @click="renewTlsCertificate(endpoint.credential_id)"
                    :disabled="renewingCredentialId === endpoint.credential_id"
                    class="px-2 py-1 rounded-sm text-xs bg-autobot-pill-info-bg hover:bg-autobot-info-bg text-autobot-text-primary disabled:opacity-50"
                    :aria-label="$t('securityView.renewCertificateFor', { hostname: endpoint.hostname })"
                  >
                    {{ renewingCredentialId === endpoint.credential_id ? '...' : $t('securityView.renew') }}
                  </button>
                  <button
                    @click="rotateTlsCertificate(endpoint.credential_id)"
                    :disabled="rotatingCredentialId === endpoint.credential_id"
                    class="px-2 py-1 rounded-sm text-xs bg-autobot-illus-2-tint hover:bg-(--i2t-hover) text-autobot-text-primary disabled:opacity-50"
                    :aria-label="$t('securityView.rotateCertificateFor', { hostname: endpoint.hostname })"
                  >
                    {{ rotatingCredentialId === endpoint.credential_id ? '...' : $t('securityView.rotate') }}
                  </button>
                  <button
                    @click="toggleTlsCertificateActive(endpoint.credential_id, endpoint.is_active)"
                    :class="[
                      'px-2 py-1 rounded-sm text-xs',
                      endpoint.is_active
                        ? 'bg-autobot-bg-tertiary hover:bg-autobot-bg-active text-autobot-text-secondary'
                        : 'bg-autobot-pill-ok-bg hover:bg-(--ok-bg-hover) text-autobot-pill-ok-fg'
                    ]"
                    :aria-label="endpoint.is_active ? $t('securityView.disableCertificateFor', { hostname: endpoint.hostname }) : $t('securityView.enableCertificateFor', { hostname: endpoint.hostname })"
                  >
                    {{ endpoint.is_active ? $t('securityView.disable') : $t('securityView.enable') }}
                  </button>
                  <button
                    @click="deleteTlsCertificate(endpoint.credential_id)"
                    class="px-2 py-1 rounded-sm text-xs bg-autobot-error-bg hover:bg-(--color-error-bg-hover) text-autobot-alert-text"
                    :aria-label="$t('securityView.deleteCertificateFor', { hostname: endpoint.hostname })"
                  >{{ $t('securityView.delete') }}</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Audit Logs -->
    <div v-else-if="activeTab === 'audit'" role="tabpanel" :aria-label="$t('securityView.auditLogs')">
      <!-- Filters -->
      <div class="mb-4 flex gap-4">
        <label for="audit-category-filter" class="sr-only">{{ $t('securityView.filterByCategory') }}</label>
        <select
          id="audit-category-filter"
          v-model="auditCategoryFilter"
          @change="onAuditCategoryChange()"
          class="rounded-md border-autobot-border-strong shadow-xs focus:border-autobot-primary focus:ring-autobot-primary text-sm"
        >
          <option value="">{{ $t('securityView.allCategories') }}</option>
          <option value="authentication">{{ $t('securityView.authentication') }}</option>
          <option value="authorization">{{ $t('securityView.authorization') }}</option>
          <option value="configuration">{{ $t('securityView.configuration') }}</option>
          <option value="deployment">{{ $t('securityView.deployment') }}</option>
          <option value="node_management">{{ $t('securityView.nodeManagement') }}</option>
          <option value="service_control">{{ $t('securityView.serviceControl') }}</option>
          <option value="security">{{ $t('securityView.security') }}</option>
        </select>
      </div>

      <!-- Logs Table -->
      <div class="card overflow-hidden">
        <div v-if="auditLogs.length === 0" class="p-6 text-center text-autobot-text-tertiary">{{ $t('securityView.noAuditLogsFound') }}</div>
        <table v-else class="min-w-full divide-y divide-autobot-border">
          <thead class="bg-autobot-bg-secondary">
            <tr>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.time') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.user') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.category') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.action') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.resource') }}</th>
              <th scope="col" class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('securityView.status') }}</th>
            </tr>
          </thead>
          <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border">
            <tr v-for="log in auditLogs" :key="log.log_id">
              <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
                {{ formatCompactRelativeTime(log.timestamp) }}
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-primary">
                {{ log.username || '-' }}
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm">
                <span class="px-2 py-1 rounded-full text-xs bg-autobot-bg-tertiary text-autobot-text-secondary">
                  {{ log.category }}
                </span>
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-primary">
                {{ log.action }}
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
                {{ log.resource_type || '-' }}
              </td>
              <td class="px-6 py-4 whitespace-nowrap">
                <span
                  :class="[
                    'px-2 py-1 rounded-full text-xs',
                    log.success ? 'bg-autobot-success-bg text-autobot-success-hover' : 'bg-autobot-error-bg text-autobot-error-hover'
                  ]"
                >
                  {{ log.success ? $t('securityView.success') : $t('securityView.failed') }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
        <div
          v-if="auditLogsTotal > auditPerPage"
          class="px-6 py-4 border-t border-autobot-border flex items-center justify-between gap-4"
        >
          <span class="text-sm text-autobot-text-tertiary" role="status">{{ $t('securityView.showingCountOfValue1Logs', { count: auditLogs.length, value1: auditLogsTotal }) }}</span>
          <div class="flex items-center gap-3">
            <BasePagination
              class="flex-1"
              :page="auditPage"
              :total-pages="auditTotalPages"
              :labels="{ previous: $t('securityView.previous'), next: $t('securityView.next') }"
              :label="$t('securityView.paginationAria')"
              @update:page="auditGoTo"
            >
              <template #summary>{{ $t('securityView.pageValue0OfValue1', { value0: auditPage, value1: auditTotalPages }) }}</template>
            </BasePagination>
          </div>
        </div>
      </div>
    </div>

    <!-- Threat Detection -->
    <div v-else-if="activeTab === 'threats'" role="tabpanel" :aria-label="$t('securityView.threatDetection')">
      <!-- Summary Cards -->
      <div v-if="threatSummary" class="grid grid-cols-1 md:grid-cols-5 gap-4 mb-6">
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.total24h') }}</div>
          <div class="text-2xl font-bold text-autobot-text-primary">{{ threatSummary.total_threats }}</div>
        </div>
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.critical') }}</div>
          <div class="text-2xl font-bold text-autobot-error">{{ threatSummary.critical }}</div>
        </div>
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.high') }}</div>
          <div class="text-2xl font-bold text-autobot-warning">{{ threatSummary.high }}</div>
        </div>
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.medium') }}</div>
          <div class="text-2xl font-bold text-autobot-warning">{{ threatSummary.medium }}</div>
        </div>
        <div class="card p-4">
          <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('securityView.resolved') }}</div>
          <div class="text-2xl font-bold text-autobot-success">{{ threatSummary.resolved }}</div>
        </div>
      </div>

      <!-- Filters -->
      <div class="mb-4 flex gap-4">
        <label for="event-severity-filter" class="sr-only">{{ $t('securityView.filterBySeverity') }}</label>
        <select
          id="event-severity-filter"
          v-model="eventSeverityFilter"
          @change="onEventSeverityChange()"
          class="rounded-md border-autobot-border-strong shadow-xs focus:border-autobot-primary focus:ring-autobot-primary text-sm"
        >
          <option value="">{{ $t('securityView.allSeverities') }}</option>
          <option value="critical">{{ $t('securityView.critical') }}</option>
          <option value="high">{{ $t('securityView.high') }}</option>
          <option value="medium">{{ $t('securityView.medium') }}</option>
          <option value="low">{{ $t('securityView.low') }}</option>
        </select>
      </div>

      <!-- Events List -->
      <div class="card">
        <div v-if="securityEvents.length === 0" class="p-6 text-center text-autobot-text-tertiary">{{ $t('securityView.noSecurityEventsFound') }}</div>
        <div v-else class="divide-y divide-autobot-border">
          <div
            v-for="event in securityEvents"
            :key="event.event_id"
            class="p-4 hover:bg-autobot-bg-hover"
          >
            <div class="flex items-start justify-between">
              <div class="flex items-start gap-3">
                <div
                  :class="['w-3 h-3 mt-1 rounded-full', severityColors[event.severity]]"
                  role="img"
                  :aria-label="$t('securityView.severityLabel', { severity: severityName(event.severity) })"
                ></div>
                <div>
                  <div class="font-medium text-autobot-text-primary">{{ event.title }}</div>
                  <div class="text-sm text-autobot-text-tertiary mt-1">{{ event.description || $t('securityView.noDescription') }}</div>
                  <div class="text-xs text-autobot-text-tertiary mt-2">
                    {{ event.source_ip ? `IP: ${event.source_ip}` : '' }}
                    {{ event.source_user ? ` | User: ${event.source_user}` : '' }}
                    | {{ formatCompactRelativeTime(event.timestamp) }}
                  </div>
                </div>
              </div>
              <div class="flex items-center gap-2">
                <span
                  :class="[
                    'px-2 py-1 rounded-sm text-xs',
                    event.is_resolved
                      ? 'bg-autobot-success-bg text-autobot-success-hover'
                      : event.is_acknowledged
                      ? 'bg-autobot-warning-bg text-autobot-warning-hover'
                      : 'bg-autobot-bg-tertiary text-autobot-text-secondary'
                  ]"
                >
                  {{ event.is_resolved ? $t('securityView.resolved') : event.is_acknowledged ? $t('securityView.acknowledged') : $t('securityView.new') }}
                </span>
                <div v-if="!event.is_resolved" class="flex gap-1">
                  <button
                    v-if="!event.is_acknowledged"
                    @click="acknowledgeEvent(event.event_id)"
                    class="px-2 py-1 text-xs bg-autobot-bg-tertiary hover:bg-autobot-bg-active rounded-sm"
                    :aria-label="$t('securityView.acknowledgeEvent', { title: event.title })"
                  >{{ $t('securityView.ack') }}</button>
                  <button
                    @click="resolveEvent(event.event_id)"
                    class="px-2 py-1 text-xs bg-autobot-success-bg hover:bg-(--color-success-bg-hover) text-autobot-text-primary rounded-sm"
                    :aria-label="$t('securityView.resolveEvent', { title: event.title })"
                  >{{ $t('securityView.resolve') }}</button>
                </div>
              </div>
            </div>
          </div>
        </div>
        <div
          v-if="eventsTotal > eventsPerPage"
          class="px-6 py-4 border-t border-autobot-border flex items-center justify-between gap-4"
        >
          <span class="text-sm text-autobot-text-tertiary" role="status">{{ $t('securityView.showingCountOfValue1Events', { count: securityEvents.length, value1: eventsTotal }) }}</span>
          <div class="flex items-center gap-3">
            <BasePagination
              class="flex-1"
              :page="eventsPage"
              :total-pages="eventsTotalPages"
              :labels="{ previous: $t('securityView.previous'), next: $t('securityView.next') }"
              :label="$t('securityView.paginationAria')"
              @update:page="eventsGoTo"
            >
              <template #summary>{{ $t('securityView.pageValue0OfValue1', { value0: eventsPage, value1: eventsTotalPages }) }}</template>
            </BasePagination>
          </div>
        </div>
      </div>
    </div>

    <!-- Security Policies -->
    <div v-else-if="activeTab === 'policies'" role="tabpanel" :aria-label="$t('securityView.securityPolicies')">
      <!-- Policies List -->
      <div class="card">
        <div v-if="policies.length === 0" class="p-6 text-center text-autobot-text-tertiary">{{ $t('securityView.noSecurityPoliciesConfiguredCreateYour') }}</div>
        <div v-else class="divide-y divide-autobot-border">
          <div
            v-for="policy in policies"
            :key="policy.policy_id"
            class="p-4 hover:bg-autobot-bg-hover"
          >
            <div class="flex items-start justify-between">
              <div>
                <div class="font-medium text-autobot-text-primary">{{ policy.name }}</div>
                <div class="text-sm text-autobot-text-tertiary mt-1">{{ policy.description || $t('securityView.noDescription') }}</div>
                <div class="flex items-center gap-4 mt-2 text-xs text-autobot-text-tertiary">
                  <span>{{ $t('securityView.categoryValue0', { value0: policy.category }) }}</span>
                  <span v-if="policy.compliance_score !== null">{{ $t('securityView.complianceValue0', { value0: policy.compliance_score?.toFixed(1) }) }}</span>
                  <span v-if="policy.violations_count > 0" class="text-autobot-warning">{{ $t('securityView.value0Violations', { value0: policy.violations_count }) }}</span>
                </div>
              </div>
              <div class="flex items-center gap-2">
                <span
                  :class="[
                    'px-2 py-1 rounded-sm text-xs',
                    policy.status === 'active'
                      ? 'bg-autobot-success-bg text-autobot-success-hover'
                      : policy.status === 'inactive'
                      ? 'bg-autobot-bg-tertiary text-autobot-text-secondary'
                      : 'bg-autobot-warning-bg text-autobot-warning-hover'
                  ]"
                >
                  {{ policy.status }}
                </span>
                <button
                  @click="togglePolicyEnforcement(policy.policy_id, policy.is_enforced)"
                  :class="[
                    'px-3 py-1 text-xs rounded-sm',
                    policy.is_enforced
                      ? 'bg-autobot-pill-bad-bg hover:bg-(--bad-bg-hover) text-autobot-pill-bad-fg'
                      : 'bg-autobot-success-bg hover:bg-(--color-success-bg-hover) text-autobot-pill-ok-fg'
                  ]"
                  :aria-label="policy.is_enforced ? $t('securityView.disablePolicy', { name: policy.name }) : $t('securityView.enablePolicy', { name: policy.name })"
                >
                  {{ policy.is_enforced ? $t('securityView.disable') : $t('securityView.enable') }}
                </button>
              </div>
            </div>
          </div>
        </div>
        <div
          v-if="policiesTotal > policiesPerPage"
          class="px-6 py-4 border-t border-autobot-border flex items-center justify-between gap-4"
        >
          <span class="text-sm text-autobot-text-tertiary" role="status">{{ $t('securityView.showingCountOfValue1Policies', { count: policies.length, value1: policiesTotal }) }}</span>
          <div class="flex items-center gap-3">
            <BasePagination
              class="flex-1"
              :page="policiesPage"
              :total-pages="policiesTotalPages"
              :labels="{ previous: $t('securityView.previous'), next: $t('securityView.next') }"
              :label="$t('securityView.paginationAria')"
              @update:page="policiesGoTo"
            >
              <template #summary>{{ $t('securityView.pageValue0OfValue1', { value0: policiesPage, value1: policiesTotalPages }) }}</template>
            </BasePagination>
          </div>
        </div>
      </div>
    </div>

    <!-- Upload Certificate Modal -->
    <BaseModal
      v-model="showUploadModal"
      :title="$t('securityView.uploadTLSCertificate')"
      width="42rem"
      :close-label="$t('securityView.closeUploadDialog')"
    >
      <div class="space-y-4">
        <div>
          <label for="cert-node-id" class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('securityView.nodeID') }}</label>
          <input
            id="cert-node-id"
            v-model="selectedNodeId"
            type="text"
            :placeholder="$t('securityView.enterNodeID')"
            class="w-full rounded-md border-autobot-border-strong shadow-xs focus:border-autobot-primary focus:ring-autobot-primary"
          />
        </div>

        <div>
          <label for="cert-name" class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('securityView.certificateNameOptional') }}</label>
          <input
            id="cert-name"
            v-model="uploadForm.name"
            type="text"
            :placeholder="$t('securityView.eGRedisServerApiClient')"
            class="w-full rounded-md border-autobot-border-strong shadow-xs focus:border-autobot-primary focus:ring-autobot-primary"
          />
        </div>

        <div>
          <label for="cert-ca" class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('securityView.cACertificatePEM') }}</label>
          <textarea
            id="cert-ca"
            v-model="uploadForm.ca_cert"
            rows="4"
            :placeholder="$t('securityView.pemCertificateHint')"
            class="w-full rounded-md border-autobot-border-strong shadow-xs focus:border-autobot-primary focus:ring-autobot-primary font-mono text-xs"
          ></textarea>
        </div>

        <div>
          <label for="cert-server" class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('securityView.serverCertificatePEM') }}</label>
          <textarea
            id="cert-server"
            v-model="uploadForm.server_cert"
            rows="4"
            :placeholder="$t('securityView.pemCertificateHint')"
            class="w-full rounded-md border-autobot-border-strong shadow-xs focus:border-autobot-primary focus:ring-autobot-primary font-mono text-xs"
          ></textarea>
        </div>

        <div>
          <label for="cert-key" class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('securityView.privateKeyPEM') }}</label>
          <textarea
            id="cert-key"
            v-model="uploadForm.server_key"
            rows="4"
            :placeholder="$t('securityView.pemKeyHint')"
            class="w-full rounded-md border-autobot-border-strong shadow-xs focus:border-autobot-primary focus:ring-autobot-primary font-mono text-xs"
          ></textarea>
          <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('securityView.thePrivateKeyWillBeEncrypted') }}</p>
        </div>
      </div>
      <template #actions>
        <button
          @click="showUploadModal = false"
          class="btn btn-secondary"
        >{{ $t('securityView.cancel') }}</button>
        <button
          @click="uploadTlsCertificate"
          class="btn btn-primary"
        >{{ $t('securityView.upload') }}</button>
      </template>
    </BaseModal>
  </div>
</template>

<style scoped>
/* Screen reader only utility (Issue #754) */
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border-width: 0;
}
</style>
