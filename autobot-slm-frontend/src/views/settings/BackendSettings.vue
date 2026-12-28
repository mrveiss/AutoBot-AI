<script setup lang="ts">
import { BaseAlert, BaseSwitch } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * BackendSettings - Backend configuration
 *
 * Configure backend server settings and connections.
 */

import { ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingConflictAlert from '@/components/common/SettingConflictAlert.vue'
import { getSlmApiBase } from '@/config/ssot-config'
import { useAutobotApi } from '@/composables/useAutobotApi'
import { fillFromSettings, listSettings, StaleSettingError, upsertSetting } from '@/utils/slmSettingsApi'

// `getSlmApiBase()` is used for DISPLAY only (the "API endpoint" field and the
// summary row): it reports the SLM API base the operator is pointed at. Every
// transport call goes through the canonical client (#13140). #15761 replaces
// the former `authStore.getApiUrl()`, which diverged from this resolver in DEV.
const { t } = useI18n()
const autobotApi = useAutobotApi()
const loading = ref(false)
/** The stored values are on screen; until then nothing can be saved over them (#22424). */
const loaded = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
/** The last save was refused: someone changed a setting since this panel loaded (#22424). */
const conflict = ref(false)
const testingConnection = ref(false)
const connectionStatus = ref<'unknown' | 'connected' | 'failed'>('unknown')
const responseTime = ref<number | null>(null)

const DEFAULTS = {
  api_endpoint: '',
  server_host: '0.0.0.0',
  server_port: 8001,
  heartbeat_timeout: '60',
  auto_reconcile: false,
  backup_retention: '30',
  log_level: 'INFO',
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

    // Set API endpoint from the SLM API base if not in settings
    if (!settings.value.api_endpoint) {
      settings.value.api_endpoint = getSlmApiBase()
    }
    loaded.value = true
    conflict.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.backendSettings.failedToLoadSettings')
  } finally {
    loading.value = false
  }
}

async function testConnection(): Promise<void> {
  testingConnection.value = true
  connectionStatus.value = 'unknown'
  responseTime.value = null

  try {
    const startTime = Date.now()
    // #13079: `probeBackendHealth` accepts every status code, so an
    // unauthorised backend still reports as reachable and the probe cannot
    // trip the 401 interceptor that clears `autobot_access_token` — a
    // connectivity diagnostic must never log the operator out.
    const probe = await autobotApi.probeBackendHealth()

    responseTime.value = Date.now() - startTime
    connectionStatus.value = probe.ok ? 'connected' : 'failed'
  } catch {
    connectionStatus.value = 'failed'
  } finally {
    testingConnection.value = false
  }
}

async function saveSetting(key: string, value: string | number | boolean): Promise<void> {
  saving.value = true
  error.value = null
  conflict.value = false
  success.value = null

  try {
    const ok = await upsertSetting(key, { value: String(value) })

    if (!ok) {
      throw new Error(t('settings.backendSettings.failedToSaveSetting'))
    }

    success.value = t('settings.monitoringSettings.settingSaved')
    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    if (e instanceof StaleSettingError) conflict.value = true
    else error.value = e instanceof Error ? e.message : t('settings.backendSettings.failedToSaveSetting')
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  fetchSettings()
  testConnection()
})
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

      <!-- Connection Status -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 mb-6">
        <div class="flex items-center justify-between">
          <div class="flex items-center gap-4">
            <div
              :class="[
                'w-4 h-4 rounded-full',
                connectionStatus === 'connected' ? 'bg-autobot-dot-ok' : '',
                connectionStatus === 'failed' ? 'bg-autobot-dot-bad' : '',
                connectionStatus === 'unknown' ? 'bg-autobot-dot-idle' : '',
              ]"
            ></div>
            <div>
              <p class="font-medium text-autobot-text-primary">
                {{ connectionStatus === 'connected' ? $t('settings.backendSettings.connectedToBackend') : connectionStatus === 'failed' ? $t('settings.backendSettings.connectionFailed') : $t('settings.backendSettings.checking') }}
              </p>
              <p v-if="responseTime !== null" class="text-sm text-autobot-text-tertiary">{{ $t('settings.backendSettings.responseTimeValue0Ms', { value0: responseTime }) }}</p>
            </div>
          </div>
          <button
            @click="testConnection"
            :disabled="testingConnection"
            class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active disabled:opacity-50 flex items-center gap-2"
          >
            <svg
              :class="['w-4 h-4', { 'animate-spin': testingConnection }]"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
            {{ $t('settings.backendSettings.test') }}
          </button>
        </div>
      </div>

      <!-- SLM Settings -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 mb-6">
        <h2 class="text-lg font-semibold mb-6">{{ $t('settings.backendSettings.sLMConfiguration') }}</h2>

        <div class="space-y-6">
          <!-- Heartbeat Timeout -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.backendSettings.heartbeatTimeout') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.backendSettings.timeBeforeANode') }}</p>
            </div>
            <div class="flex gap-2">
              <input
                v-model="settings.heartbeat_timeout"
                type="number"
                min="10"
                max="300"
                class="w-32 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
              />
              <button
                @click="saveSetting('heartbeat_timeout', settings.heartbeat_timeout)"
                :disabled="saving || !loaded"
                class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
              >
                {{ $t('settings.backendSettings.save') }}
              </button>
            </div>
          </div>

          <!-- Auto Reconcile -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.backendSettings.autoReconciliation') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.backendSettings.automaticallyAttemptToFix') }}</p>
            </div>
            <BaseSwitch
                v-model="settings.auto_reconcile"
                :label="$t('settings.backendSettings.autoReconciliation')"
                :disabled="saving || !loaded"
                @change="(on) => saveSetting('auto_reconcile', on)"
              />
          </div>

          <!-- Backup Retention -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.backendSettings.backupRetention') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.backendSettings.howLongToKeep') }}</p>
            </div>
            <select
              v-model="settings.backup_retention"
              :disabled="saving || !loaded"
              @change="saveSetting('backup_retention', settings.backup_retention)"
              class="w-40 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            >
              <option value="7">{{ $t('settings.backendSettings.7Days') }}</option>
              <option value="14">{{ $t('settings.backendSettings.14Days') }}</option>
              <option value="30">{{ $t('settings.backendSettings.30Days') }}</option>
              <option value="60">{{ $t('settings.backendSettings.60Days') }}</option>
              <option value="90">{{ $t('settings.backendSettings.90Days') }}</option>
            </select>
          </div>

          <!-- Log Level -->
          <div class="flex items-center justify-between">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.backendSettings.logLevel') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.backendSettings.backendLoggingVerbosity') }}</p>
            </div>
            <select
              v-model="settings.log_level"
              :disabled="saving || !loaded"
              @change="saveSetting('log_level', settings.log_level)"
              class="w-40 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            >
              <option value="DEBUG">{{ $t('settings.backendSettings.debug') }}</option>
              <option value="INFO">{{ $t('settings.backendSettings.info') }}</option>
              <option value="WARNING">{{ $t('settings.backendSettings.warning') }}</option>
              <option value="ERROR">{{ $t('settings.backendSettings.error') }}</option>
            </select>
          </div>
        </div>
      </div>

      <!-- Server Info -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <h2 class="text-lg font-semibold mb-6">{{ $t('settings.backendSettings.serverConfiguration') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mb-4">
          {{ $t('settings.backendSettings.theseSettingsAreRead') }}
        </p>

        <div class="space-y-4">
          <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.backendSettings.aPIEndpoint') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.backendSettings.currentBackendAPIURL') }}</p>
            </div>
            <p class="font-mono text-sm text-autobot-text-secondary bg-autobot-bg-tertiary px-3 py-1 rounded-sm">
              {{ settings.api_endpoint || getSlmApiBase() }}
            </p>
          </div>

          <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.backendSettings.serverHost') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.backendSettings.bindAddress') }}</p>
            </div>
            <p class="font-mono text-sm text-autobot-text-secondary bg-autobot-bg-tertiary px-3 py-1 rounded-sm">
              {{ settings.server_host }}
            </p>
          </div>

          <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.backendSettings.serverPort') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.backendSettings.aPIPort') }}</p>
            </div>
            <p class="font-mono text-sm text-autobot-text-secondary bg-autobot-bg-tertiary px-3 py-1 rounded-sm">
              {{ settings.server_port }}
            </p>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
