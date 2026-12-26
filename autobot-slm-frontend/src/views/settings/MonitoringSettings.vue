<script setup lang="ts">
import { BaseAlert, BaseSwitch, createLogger, useToast } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * MonitoringSettings - Monitoring configuration
 *
 * Configure Prometheus, Grafana, and monitoring stack settings.
 */

import { ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingConflictAlert from '@/components/common/SettingConflictAlert.vue'
import { getGrafanaUrl, getPrometheusUrl } from '@/config/ssot-config'
import { fillFromSettings, listSettings, StaleSettingError, upsertSetting } from '@/utils/slmSettingsApi'

const logger = createLogger('MonitoringSettings')
const { t } = useI18n()
const { showToast } = useToast()

const loading = ref(false)
/** The stored values are on screen; until then nothing can be saved over them (#22424). */
const loaded = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
/** The last save was refused: someone changed a setting since this panel loaded (#22424). */
const conflict = ref(false)

const DEFAULTS = {
  monitoring_location: 'local',
  prometheus_url: getPrometheusUrl(),
  grafana_url: getGrafanaUrl(),
  scrape_interval: '15',
  retention_days: '30',
  alerting_enabled: true,
}
const settings = ref({ ...DEFAULTS })

async function fetchSettings(): Promise<void> {
  loading.value = true
  loaded.value = false
  error.value = null

  try {
    // #13140: canonical SLM client. A rejected session now surfaces as an
    // error (and clears the session) instead of being swallowed and leaving
    // the panel showing its hard-coded defaults.
    const data = await listSettings()
    settings.value = { ...DEFAULTS }
    fillFromSettings(settings.value, data)
    loaded.value = true
    conflict.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.monitoringSettings.failedToLoadSettings')
  } finally {
    loading.value = false
  }
}

async function saveSetting(key: string, value: string): Promise<void> {
  saving.value = true
  error.value = null
  conflict.value = false
  success.value = null

  try {
    const ok = await upsertSetting(key, { value })

    if (!ok) {
      throw new Error(t('settings.monitoringSettings.failedToSaveSetting'))
    }

    success.value = t('settings.monitoringSettings.settingSaved')
    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    if (e instanceof StaleSettingError) conflict.value = true
    else error.value = e instanceof Error ? e.message : t('settings.monitoringSettings.failedToSaveSetting')
  } finally {
    saving.value = false
  }
}

async function deployMonitoringRole(): Promise<void> {
  showToast(t('settings.monitoringSettings.deployViaAnsible'), 'info')
}

async function testPrometheusConnection(): Promise<void> {
  try {
    // Prometheus is a separate service, not the SLM or autobot backend: it has
    // its own origin, no SLM bearer token applies, and its liveness endpoint is
    // deliberately unauthenticated. Neither canonical client can address it.
    // eslint-disable-next-line no-restricted-syntax
    const response = await fetch(`${getPrometheusUrl()}/-/healthy`)
    if (response.ok) {
      success.value = t('settings.monitoringSettings.prometheusConnected')
      setTimeout(() => { success.value = null }, 3000)
    } else {
      error.value = t('settings.monitoringSettings.prometheusFailed')
    }
  } catch (e) {
    logger.warn('Prometheus connection test failed:', e)
    error.value = t('settings.monitoringSettings.prometheusUnreachable')
  }
}

async function testGrafanaConnection(): Promise<void> {
  try {
    // Grafana, same reasoning as the Prometheus probe above: a different
    // service on a different origin, outside both canonical clients' scope.
    // eslint-disable-next-line no-restricted-syntax
    const response = await fetch(`${getGrafanaUrl()}/api/health`)
    if (response.ok) {
      success.value = t('settings.monitoringSettings.grafanaConnected')
      setTimeout(() => { success.value = null }, 3000)
    } else {
      error.value = t('settings.monitoringSettings.grafanaFailed')
    }
  } catch (e) {
    logger.warn('Grafana connection test failed:', e)
    error.value = t('settings.monitoringSettings.grafanaUnreachable')
  }
}

onMounted(fetchSettings)
</script>

<template>
  <div class="p-6">
    <!-- Loading -->
    <div v-if="loading" class="flex items-center justify-center py-8">
      <svg class="animate-spin w-8 h-8 text-autobot-primary" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
      </svg>
    </div>

    <template v-else>
      <!-- Messages -->
      <BaseAlert v-if="error" variant="error" class="mb-4" :message="error" />
      <SettingConflictAlert v-if="conflict" class="mb-4" @reload="fetchSettings" />
      <BaseAlert v-if="success" variant="success" class="mb-4" :message="success" />

      <!-- Settings Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 mb-6">
        <h2 class="text-lg font-semibold mb-6">{{ $t('settings.monitoringSettings.monitoringConfiguration') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mb-6">
          {{ $t('settings.monitoringSettings.configureWherePrometheusAnd') }}
        </p>

        <div class="space-y-6">
          <!-- Monitoring Location -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.monitoringSettings.monitoringLocation') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.monitoringSettings.chooseWhereMonitoringServices') }}</p>
            </div>
            <select
              v-model="settings.monitoring_location"
              :disabled="saving || !loaded"
              @change="saveSetting('monitoring_location', settings.monitoring_location)"
              class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            >
              <option value="local">{{ $t('settings.monitoringSettings.localOnSLMHost') }}</option>
              <option value="external">{{ $t('settings.monitoringSettings.externalSeparateHost') }}</option>
            </select>
          </div>

          <!-- Prometheus URL -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.monitoringSettings.prometheusURL') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.monitoringSettings.uRLToAccessPrometheus') }}</p>
            </div>
            <div class="flex gap-2">
              <input
                v-model="settings.prometheus_url"
                type="text"
                class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
              />
              <button
                @click="testPrometheusConnection"
                class="px-3 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active"
                :title="$t('settings.monitoringSettings.testConnection')"
              >
                <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
                </svg>
              </button>
              <button
                @click="saveSetting('prometheus_url', settings.prometheus_url)"
                :disabled="saving || !loaded"
                class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
              >
                {{ $t('settings.monitoringSettings.save') }}
              </button>
            </div>
          </div>

          <!-- Grafana URL -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.monitoringSettings.grafanaURL') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.monitoringSettings.uRLToAccessGrafana') }}</p>
            </div>
            <div class="flex gap-2">
              <input
                v-model="settings.grafana_url"
                type="text"
                class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
              />
              <button
                @click="testGrafanaConnection"
                class="px-3 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active"
                :title="$t('settings.monitoringSettings.testConnection')"
              >
                <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
                </svg>
              </button>
              <button
                @click="saveSetting('grafana_url', settings.grafana_url)"
                :disabled="saving || !loaded"
                class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
              >
                {{ $t('settings.monitoringSettings.save') }}
              </button>
            </div>
          </div>

          <!-- Scrape Interval -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.monitoringSettings.scrapeInterval') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.monitoringSettings.howOftenPrometheusCollects') }}</p>
            </div>
            <select
              v-model="settings.scrape_interval"
              class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            >
              <option value="10">{{ $t('settings.monitoringSettings.10Seconds') }}</option>
              <option value="15">{{ $t('settings.monitoringSettings.15Seconds') }}</option>
              <option value="30">{{ $t('settings.monitoringSettings.30Seconds') }}</option>
              <option value="60">{{ $t('settings.monitoringSettings.1Minute') }}</option>
            </select>
          </div>

          <!-- Retention -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.monitoringSettings.dataRetention') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.monitoringSettings.howLongToKeep') }}</p>
            </div>
            <select
              v-model="settings.retention_days"
              class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            >
              <option value="7">{{ $t('settings.monitoringSettings.7Days') }}</option>
              <option value="15">{{ $t('settings.monitoringSettings.15Days') }}</option>
              <option value="30">{{ $t('settings.monitoringSettings.30Days') }}</option>
              <option value="60">{{ $t('settings.monitoringSettings.60Days') }}</option>
              <option value="90">{{ $t('settings.monitoringSettings.90Days') }}</option>
            </select>
          </div>

          <!-- Alerting -->
          <div class="flex items-center justify-between">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.monitoringSettings.alerting') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.monitoringSettings.enableAlertNotifications') }}</p>
            </div>
            <BaseSwitch v-model="settings.alerting_enabled" :label="$t('settings.monitoringSettings.alerting')" />
          </div>
        </div>
      </div>

      <!-- Deploy Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <h3 class="font-semibold text-autobot-text-primary mb-2">{{ $t('settings.monitoringSettings.deployMonitoringStack') }}</h3>
        <p class="text-sm text-autobot-text-tertiary mb-4">
          {{ $t('settings.monitoringSettings.useAnsibleToDeploy') }}
        </p>
        <button
          @click="deployMonitoringRole"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover flex items-center gap-2"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
          {{ $t('settings.monitoringSettings.deployMonitoringRole') }}
        </button>
      </div>
    </template>
  </div>
</template>
