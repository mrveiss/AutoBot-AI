<template>
  <div class="threat-intel-settings">
    <!-- Header -->
    <div class="settings-header">
      <h2 class="settings-title">{{ t('security.threatSettings.title') }}</h2>
      <p class="settings-subtitle">{{ t('security.threatSettings.subtitle') }}</p>
    </div>

    <!-- A failed load is shown as a failure, never as default values (retry via the button below) -->
    <BaseAlert
      v-if="loadFailed"
      variant="error"
      :message="t('security.threatSettings.loadFailed')"
      class="load-alert"
    />

    <!-- Current Status -->
    <div v-if="loaded" class="status-banner" :class="status.any_service_configured ? 'active' : 'inactive'">
      <span class="status-icon">{{ status.any_service_configured ? '🛡️' : '⚠️' }}</span>
      <span class="status-text">
        {{ status.any_service_configured
          ? t('security.threatSettings.statusActive')
          : t('security.threatSettings.statusInactive') }}
      </span>
    </div>

    <!-- Provider sections: status only, keys live on /secrets -->
    <div v-for="provider in loaded ? providers : []" :key="provider.id" class="settings-section" :data-provider="provider.id">
      <div class="section-header">
        <div class="service-info">
          <h3>{{ t(provider.titleKey) }}</h3>
          <BaseBadge
            :variant="isConfigured(provider.id) ? 'success' : 'error'"
            :label="isConfigured(provider.id)
              ? t('security.threatSettings.configured')
              : t('security.threatSettings.notConfigured')"
          />
        </div>
        <a
          v-if="status.key_urls[provider.id]"
          :href="status.key_urls[provider.id]"
          target="_blank" rel="noopener noreferrer" class="external-link">
          {{ t('security.threatSettings.getApiKey') }}
        </a>
      </div>
      <div class="section-content">
        <p class="service-description">{{ t(provider.descKey) }}</p>
        <BaseAlert
          v-if="quotaOf(provider.id)?.exhausted"
          variant="warning"
          :message="t('security.threatSettings.quotaExhausted')"
          class="quota-alert"
        />
        <div v-if="isConfigured(provider.id)" class="service-stats">
          <div v-if="limitsOf(provider.id)?.requests_per_minute" class="stat">
            <span class="stat-label">{{ t('security.threatSettings.rateLimit') }}</span>
            <span class="stat-value">{{
              t('security.threatSettings.reqPerMin', {
                count: limitsOf(provider.id)?.requests_per_minute,
              })
            }}</span>
          </div>
          <div class="stat">
            <span class="stat-label">{{ t('security.threatSettings.remaining') }}</span>
            <span class="stat-value">{{
              t('security.threatSettings.requestsCount', {
                count: limitsOf(provider.id)?.remaining_requests ?? 0,
              })
            }}</span>
          </div>
          <div v-for="period in quotaPeriods(provider.id)" :key="period.id" class="stat">
            <span class="stat-label">{{ t(period.labelKey) }}</span>
            <span class="stat-value">{{ period.text }}</span>
          </div>
        </div>
        <BaseButton variant="outline" size="sm" :as="RouterLink" to="/secrets">
          {{ t('security.threatSettings.manageKey') }}
        </BaseButton>
      </div>
    </div>

    <!-- Cache -->
    <div v-if="loaded" class="settings-section">
      <div class="section-header">
        <div class="service-info">
          <h3>{{ t('security.threatSettings.cacheSettings') }}</h3>
          <BaseBadge variant="success" :label="t('security.threatSettings.cacheActive')" />
        </div>
      </div>
      <div class="section-content">
        <p class="service-description">{{ t('security.threatSettings.cacheDesc') }}</p>
        <div class="cache-stats">
          <div class="stat">
            <span class="stat-label">{{ t('security.threatSettings.cacheEntries') }}</span>
            <span class="stat-value">{{ status.cache_stats?.size || 0 }}</span>
          </div>
          <div class="stat">
            <span class="stat-label">{{ t('security.threatSettings.cacheTtl') }}</span>
            <span class="stat-value">{{ t('security.threatSettings.cacheTtlValue') }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Domain Security (read-only: no write endpoint exists) -->
    <div v-if="loaded" class="settings-section">
      <div class="section-header">
        <div class="service-info">
          <h3>{{ t('security.threatSettings.domainSecuritySettings') }}</h3>
        </div>
      </div>
      <div class="section-content">
        <p class="service-description">{{ t('security.threatSettings.domainSecurityDesc') }}</p>
        <div class="domain-settings">
          <div class="setting-row">
            <span class="stat-label">{{ t('security.threatSettings.requireHttps') }}</span>
            <span class="stat-value">{{ flagText(domainSettings.requireHttps) }}</span>
            <span class="setting-hint">{{ t('security.threatSettings.requireHttpsHint') }}</span>
          </div>
          <div class="setting-row">
            <span class="stat-label">{{ t('security.threatSettings.dnsVerification') }}</span>
            <span class="stat-value">{{ flagText(domainSettings.checkDns) }}</span>
            <span class="setting-hint">{{ t('security.threatSettings.dnsVerificationHint') }}</span>
          </div>
          <div class="setting-row">
            <span class="stat-label">{{ t('security.threatSettings.maxRedirects') }}</span>
            <span class="stat-value">{{ domainSettings.maxRedirects }}</span>
          </div>
        </div>
        <p class="setting-hint">{{ t('security.threatSettings.domainSettingsReadOnly') }}</p>
      </div>
    </div>

    <!-- Info Box -->
    <div class="info-box">
      <div class="info-icon">ℹ️</div>
      <div class="info-content">
        <h4>{{ t('security.threatSettings.keyLocationTitle') }}</h4>
        <p>{{ t('security.threatSettings.keyLocationInfo') }}</p>
      </div>
    </div>

    <!-- Actions -->
    <div class="settings-actions">
      <BaseButton variant="secondary" @click="refreshStatus" :disabled="loading">
        {{ loadFailed ? t('security.threatSettings.retry') : t('security.threatSettings.refreshStatus') }}
      </BaseButton>
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseAlert, BaseBadge, BaseButton } from '@autobot/ui'
import { reactive, ref, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { createLogger } from '@/utils/debugUtils'
import apiClient from '@/utils/ApiClient'
import { getApiBase } from '@/config/ssot-config'

const { t } = useI18n()
const logger = createLogger('ThreatIntelligenceSettings')

interface QuotaPeriod { limit: number; used: number | null; exhausted: boolean }
interface ProviderStatus {
  configured?: boolean
  requests_per_minute?: number
  remaining_requests?: number
  quota?: { day?: QuotaPeriod; month?: QuotaPeriod; exhausted?: boolean } | null
}

const providers = [
  {
    id: 'virustotal',
    titleKey: 'security.threatSettings.virusTotalIntegration',
    descKey: 'security.threatSettings.virusTotalDesc'
  },
  {
    id: 'urlvoid',
    titleKey: 'security.threatSettings.urlVoidIntegration',
    descKey: 'security.threatSettings.urlVoidDesc'
  }
] as const
type ProviderId = (typeof providers)[number]['id']

const loading = ref(false)
const loaded = ref(false) // true only once both requests returned; values shown are never defaults
const loadFailed = ref(false)

const status = reactive({
  any_service_configured: false,
  virustotal: null as ProviderStatus | null,
  urlvoid: null as ProviderStatus | null,
  cache_stats: null as Record<string, unknown> | null,
  key_urls: {} as Record<string, string>
})

const domainSettings = reactive({ requireHttps: true, checkDns: true, maxRedirects: 5 })

function limitsOf(id: ProviderId): ProviderStatus | null {
  return status[id]
}

function isConfigured(id: ProviderId): boolean {
  return Boolean(status[id]?.configured)
}

function quotaOf(id: ProviderId) {
  return status[id]?.quota ?? null
}

function flagText(value: boolean): string {
  return value ? t('security.threatSettings.enabledValue') : t('security.threatSettings.disabledValue')
}

function quotaText(period: QuotaPeriod): string {
  if (period.used === null) return t('security.threatSettings.quotaUnknown', { limit: period.limit })
  return t('security.threatSettings.quotaUsed', { used: period.used, limit: period.limit })
}

function quotaPeriods(id: ProviderId) {
  const quota = quotaOf(id)
  const rows = [
    { id: 'day', labelKey: 'security.threatSettings.quotaDaily', period: quota?.day },
    { id: 'month', labelKey: 'security.threatSettings.quotaMonthly', period: quota?.month }
  ]
  return rows.flatMap((r) => (r.period ? [{ id: r.id, labelKey: r.labelKey, text: quotaText(r.period) }] : []))
}

function applyStatus(data: Record<string, unknown>) {
  status.any_service_configured = data.any_service_configured as boolean
  status.virustotal = data.virustotal as ProviderStatus | null
  status.urlvoid = data.urlvoid as ProviderStatus | null
  status.cache_stats = data.cache_stats as Record<string, unknown> | null
  status.key_urls = (data.key_urls as Record<string, string> | undefined) ?? {}
}

function applyDomainStats(data: Record<string, unknown>) {
  const stats = (data.stats as Record<string, unknown>) || {}
  const settings = (stats.settings as Record<string, unknown>) || {}
  domainSettings.requireHttps = (settings.require_https as boolean) ?? true
  domainSettings.checkDns = (settings.check_dns as boolean) ?? true
  domainSettings.maxRedirects = (settings.max_redirects as number) ?? 5
}

async function refreshStatus() {
  loading.value = true
  try {
    const [statusResponse, statsResponse] = await Promise.all([
      apiClient.get(`${getApiBase()}/security/threat-intel/status`),
      apiClient.get(`${getApiBase()}/security/domain-security/stats`)
    ])
    const statusData = (statusResponse as { data?: Record<string, unknown> }).data
    const statsData = (statsResponse as { data?: Record<string, unknown> }).data
    if (!statusData || !statsData?.success) throw new Error('threat intel status response was empty')
    applyStatus(statusData)
    applyDomainStats(statsData)
    loaded.value = true
    loadFailed.value = false
  } catch (error) {
    logger.error('Failed to fetch threat intel status', error)
    loaded.value = false
    loadFailed.value = true
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  refreshStatus()
})
</script>

<style scoped>
.threat-intel-settings {
  padding: var(--spacing-4);
  max-width: 800px;
}

.settings-header {
  margin-bottom: var(--spacing-6);
}

.settings-title {
  font-size: var(--text-2xl);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin: var(--spacing-0);
}

.settings-subtitle {
  color: var(--text-secondary);
  margin: var(--spacing-1) 0 0;
  font-size: var(--text-sm);
}

/* Status Banner */
.status-banner {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  padding: var(--spacing-4);
  border-radius: var(--radius-lg);
  margin-bottom: var(--spacing-6);
}

.status-banner.active {
  background: var(--color-success-bg);
  border: 1px solid var(--color-success-border);
}

.status-banner.inactive {
  background: var(--color-warning-bg);
  border: 1px solid var(--color-warning-border);
}

.status-icon {
  font-size: var(--text-xl);
}

.status-text {
  font-weight: var(--font-medium);
  color: var(--text-primary);
}

/* Settings Sections */
.settings-section {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  margin-bottom: var(--spacing-4);
  overflow: hidden;
}

.section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-4);
  background: var(--bg-secondary);
  border-bottom: 1px solid var(--border-subtle);
}

.service-info {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
}

.service-info h3 {
  font-size: var(--text-base);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin: var(--spacing-0);
}

.external-link {
  font-size: var(--text-sm);
  color: var(--text-link);
  text-decoration: none;
}

.external-link:hover {
  color: var(--text-link-hover);
  text-decoration: underline;
}

.section-content {
  padding: var(--spacing-4);
}

.service-description {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin: 0 0 var(--spacing-4);
  line-height: var(--leading-normal);
}

/* Service Stats */
.service-stats,
.cache-stats {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-8);
  padding: var(--spacing-3);
  background: var(--bg-secondary);
  border-radius: var(--radius-md);
  margin-bottom: var(--spacing-4);
}

.quota-alert {
  margin-bottom: var(--spacing-4);
}

.stat {
  display: flex;
  gap: var(--spacing-2);
  font-size: var(--text-sm);
}

.stat-label {
  color: var(--text-secondary);
}

.stat-value {
  font-weight: var(--font-semibold);
  color: var(--text-primary);
}

/* Domain Settings */
.domain-settings {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
}

.setting-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
}

/* Info Box */
.info-box {
  display: flex;
  gap: var(--spacing-4);
  padding: var(--spacing-4);
  background: var(--color-info-bg);
  border: 1px solid var(--color-info);
  border-radius: var(--radius-lg);
  margin-bottom: var(--spacing-6);
}

.info-icon {
  font-size: var(--text-xl);
}

.info-content h4 {
  font-size: var(--text-sm);
  font-weight: var(--font-semibold);
  color: var(--color-info);
  margin: 0 0 var(--spacing-2);
}

.info-content p {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin: 0 0 var(--spacing-2);
  line-height: var(--leading-normal);
}

/* Actions */
.settings-actions {
  display: flex;
  gap: var(--spacing-3);
}
</style>
