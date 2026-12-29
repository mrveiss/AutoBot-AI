<script setup lang="ts">
import { BaseAlert, BaseSwitch, type LayoutDensity } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * GeneralSettings - General system configuration
 *
 * Handles system settings: timezone (full IANA list), NTP servers, display preferences.
 * NTP sync triggers Ansible time_sync role across all fleet nodes.
 */

import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import SettingConflictAlert from '@/components/common/SettingConflictAlert.vue'
import { useSlmDensity, DENSITY_LABEL_KEYS } from '@/composables/useSlmDensity'
import { useSlmTheme, SLM_THEME_LABEL_KEYS, type SlmTheme } from '@/composables/useSlmTheme'
// #13140: settings/setup endpoints live beside the canonical SLM client
// (ADR-008 rule 3). `TimeConfig`/`TimeSyncResult`/`WizardStatus` are the
// generated contract types re-exported from there (#13138).
import {
  fillFromSettings,
  listSettings,
  StaleSettingError,
  upsertSetting,
  getTimeConfig,
  putTimeConfig,
  syncTimeToNodes as syncTimeToNodesApi,
  getWizardStatus,
  resetWizard as resetWizardApi,
  type TimeConfig,
  type TimeSyncResult,
  type WizardStatus,
} from '@/utils/slmSettingsApi'

// #18239, #22008: the theme and the layout density are browser-side choices (localStorage), applied on
// change and not part of Save.
const theme = useSlmTheme()
const density = useSlmDensity()

const router = useRouter()
const { t } = useI18n()
const loading = ref(false)
/** The stored values are on screen; until then nothing can be saved over them (#22424). */
const loaded = ref(false)
const saving = ref(false)
const syncing = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
/** The last save was refused: someone changed a setting since this panel loaded (#22424). */
const conflict = ref(false)
const syncResult = ref<TimeSyncResult | null>(null)

const DEFAULTS = {
  system_name: 'AutoBot Production',
  default_timezone: 'UTC',
  auto_refresh: true,
  refresh_interval: '30',
}
const settings = ref({ ...DEFAULTS })

const timeConfig = ref<TimeConfig>({
  timezone: 'UTC',
  ntp_servers: ['0.pool.ntp.org', '1.pool.ntp.org', '2.pool.ntp.org', '3.pool.ntp.org'],
})

/** The time configuration as loaded; it is written only when this panel changed it (#22424). */
let loadedTimeConfig = ''

const ntpServersText = computed({
  get: () => timeConfig.value.ntp_servers.join('\n'),
  set: (val: string) => {
    timeConfig.value.ntp_servers = val
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean)
  },
})

// Full IANA timezone list from browser Intl API, with UTC first
const allTimezones = computed<string[]>(() => {
  try {
    const zones: string[] = (Intl as unknown as { supportedValuesOf: (key: string) => string[] }).supportedValuesOf('timeZone')
    return ['UTC', ...zones.filter((z) => z !== 'UTC')]
  } catch {
    // Fallback for older browsers
    return [
      'UTC',
      'America/New_York',
      'America/Chicago',
      'America/Denver',
      'America/Los_Angeles',
      'America/Anchorage',
      'America/Honolulu',
      'America/Sao_Paulo',
      'America/Toronto',
      'America/Vancouver',
      'America/Mexico_City',
      'America/Buenos_Aires',
      'America/Bogota',
      'America/Lima',
      'America/Santiago',
      'Europe/London',
      'Europe/Paris',
      'Europe/Berlin',
      'Europe/Madrid',
      'Europe/Rome',
      'Europe/Amsterdam',
      'Europe/Brussels',
      'Europe/Vienna',
      'Europe/Zurich',
      'Europe/Stockholm',
      'Europe/Oslo',
      'Europe/Copenhagen',
      'Europe/Helsinki',
      'Europe/Warsaw',
      'Europe/Prague',
      'Europe/Budapest',
      'Europe/Bucharest',
      'Europe/Sofia',
      'Europe/Athens',
      'Europe/Istanbul',
      'Europe/Kiev',
      'Europe/Moscow',
      'Europe/Riga',
      'Europe/Tallinn',
      'Europe/Vilnius',
      'Africa/Cairo',
      'Africa/Lagos',
      'Africa/Nairobi',
      'Africa/Johannesburg',
      'Africa/Casablanca',
      'Asia/Dubai',
      'Asia/Karachi',
      'Asia/Kolkata',
      'Asia/Dhaka',
      'Asia/Bangkok',
      'Asia/Jakarta',
      'Asia/Singapore',
      'Asia/Shanghai',
      'Asia/Hong_Kong',
      'Asia/Taipei',
      'Asia/Seoul',
      'Asia/Tokyo',
      'Asia/Almaty',
      'Asia/Tashkent',
      'Asia/Tehran',
      'Asia/Baghdad',
      'Asia/Beirut',
      'Asia/Riyadh',
      'Asia/Kabul',
      'Asia/Kathmandu',
      'Asia/Colombo',
      'Asia/Rangoon',
      'Asia/Kuala_Lumpur',
      'Asia/Manila',
      'Asia/Vladivostok',
      'Asia/Magadan',
      'Asia/Kamchatka',
      'Pacific/Auckland',
      'Pacific/Fiji',
      'Pacific/Guam',
      'Pacific/Honolulu',
      'Pacific/Midway',
      'Pacific/Tongatapu',
      'Australia/Sydney',
      'Australia/Melbourne',
      'Australia/Brisbane',
      'Australia/Adelaide',
      'Australia/Darwin',
      'Australia/Perth',
    ]
  }
})

async function fetchSettings(): Promise<void> {
  loading.value = true
  loaded.value = false
  error.value = null

  try {
    // #13140: canonical SLM client. A rejected session now surfaces as an
    // error (and clears the session) instead of being swallowed and leaving
    // the panel showing its hard-coded defaults — which "Save all" would then
    // have written back over the real stored settings.
    const [data, tc] = await Promise.all([listSettings(), getTimeConfig()])

    if (!tc) throw new Error(t('settings.generalSettings.failedToLoadSettings'))

    settings.value = { ...DEFAULTS }
    fillFromSettings(settings.value, data)

    timeConfig.value = tc
    settings.value.default_timezone = tc.timezone
    loadedTimeConfig = JSON.stringify(tc)
    loaded.value = true
    conflict.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.generalSettings.failedToLoadSettings')
  } finally {
    loading.value = false
  }
}

async function saveAllSettings(): Promise<void> {
  saving.value = true
  error.value = null
  conflict.value = false
  success.value = null

  try {
    // Save general settings (upsert: PUT if exists, POST if not).
    // #13140: the previous copy discarded both responses, so a rejected write
    // still reported "Settings saved successfully".
    const failed: string[] = []
    for (const [key, value] of Object.entries(settings.value)) {
      if (!(await upsertSetting(key, { value: String(value) }))) {
        failed.push(key)
      }
    }
    if (failed.length > 0) {
      throw new Error(t('settings.generalSettings.failedToSaveSettingsList', { keys: failed.join(', ') }))
    }

    // Save time config (timezone + NTP)
    timeConfig.value.timezone = settings.value.default_timezone
    const editedTimeConfig = JSON.stringify(timeConfig.value)
    if (editedTimeConfig !== loadedTimeConfig) {
      await putTimeConfig(timeConfig.value)
      loadedTimeConfig = editedTimeConfig
    }

    success.value = t('settings.generalSettings.settingsSaved')
    setTimeout(() => {
      success.value = null
    }, 3000)
  } catch (e) {
    if (e instanceof StaleSettingError) conflict.value = true
    else error.value = e instanceof Error ? e.message : t('settings.generalSettings.failedToSaveSettings')
  } finally {
    saving.value = false
  }
}

async function syncTimeToNodes(): Promise<void> {
  syncing.value = true
  syncResult.value = null
  error.value = null

  try {
    // `node_ids: null` = every fleet node. The client raises
    // `HTTP <status>: <detail>` on a non-OK response, which replaces the
    // previous raw `res.text()` body (a JSON blob) as the surfaced message.
    syncResult.value = await syncTimeToNodesApi(null)
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.generalSettings.timeSyncFailed')
  } finally {
    syncing.value = false
  }
}

// Setup Wizard on-demand access
const wizardStatus = ref<WizardStatus | null>(null)
const wizardLoading = ref(false)
const wizardResetting = ref(false)

async function fetchWizardStatus(): Promise<void> {
  wizardLoading.value = true
  try {
    // Non-critical: an unavailable status leaves the card without a badge.
    wizardStatus.value = await getWizardStatus()
  } catch {
    // Non-critical — wizard card just won't show status
  } finally {
    wizardLoading.value = false
  }
}

function launchWizard(): void {
  router.push({ name: 'setup' })
}

async function resetWizard(): Promise<void> {
  wizardResetting.value = true
  try {
    if (await resetWizardApi()) {
      await fetchWizardStatus()
      success.value = t('settings.generalSettings.setupWizardReset')
      setTimeout(() => { success.value = null }, 3000)
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.generalSettings.failedToResetWizard')
  } finally {
    wizardResetting.value = false
  }
}

onMounted(() => {
  fetchSettings()
  fetchWizardStatus()
})
</script>

<template>
  <div class="p-6 space-y-6">
    <!-- Loading -->
    <div v-if="loading" class="flex items-center justify-center py-8">
      <svg class="animate-spin w-8 h-8 text-autobot-primary" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
      </svg>
    </div>

    <template v-else>
      <!-- Messages -->
      <BaseAlert v-if="error" variant="error" :message="error" />
      <SettingConflictAlert v-if="conflict" @reload="fetchSettings" />
      <BaseAlert v-if="success" variant="success" :message="success" />

      <!-- General Settings Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <h2 class="text-lg font-semibold mb-6">{{ $t('settings.generalSettings.generalSettings') }}</h2>

        <div class="space-y-6">
          <!-- System Name -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.generalSettings.systemName') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.generalSettings.displayNameForThis') }}</p>
            </div>
            <input
              type="text"
              v-model="settings.system_name"
              class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
            />
          </div>

          <!-- Default Timezone — full IANA list -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.generalSettings.defaultTimezone') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.generalSettings.timezoneForDisplayingDatesAndTimes', { count: allTimezones.length }) }}</p>
            </div>
            <select
              v-model="settings.default_timezone"
              class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            >
              <option v-for="tz in allTimezones" :key="tz" :value="tz">{{ tz }}</option>
            </select>
          </div>

          <!-- Theme (#18239) -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label for="slm-theme" class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.generalSettings.theme') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.generalSettings.themeHint') }}</p>
            </div>
            <select
              id="slm-theme"
              :value="theme.theme.value"
              class="w-64 px-3 py-2 border border-autobot-border rounded-lg focus:ring-2 focus:ring-autobot-primary"
              @change="theme.set(($event.target as HTMLSelectElement).value as SlmTheme)"
            >
              <option v-for="name in theme.availableThemes" :key="name" :value="name">{{ $t(SLM_THEME_LABEL_KEYS[name]) }}</option>
            </select>
          </div>

          <!-- Layout density (#22008) -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label for="slm-density" class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.generalSettings.layoutDensity') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.generalSettings.layoutDensityHint') }}</p>
            </div>
            <select
              id="slm-density"
              :value="density.density.value"
              class="w-64 px-3 py-2 border border-autobot-border rounded-lg focus:ring-2 focus:ring-autobot-primary"
              @change="density.set(($event.target as HTMLSelectElement).value as LayoutDensity)"
            >
              <option v-for="name in density.availableDensities" :key="name" :value="name">{{ $t(DENSITY_LABEL_KEYS[name]) }}</option>
            </select>
          </div>

          <!-- Auto Refresh -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.generalSettings.autoRefresh') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.generalSettings.automaticallyRefreshDataOn') }}</p>
            </div>
            <BaseSwitch v-model="settings.auto_refresh" :label="$t('settings.generalSettings.autoRefresh')" />
          </div>

          <!-- Refresh Interval -->
          <div class="flex items-center justify-between">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.generalSettings.refreshInterval') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.generalSettings.howOftenToRefresh') }}</p>
            </div>
            <select
              v-model="settings.refresh_interval"
              :disabled="!settings.auto_refresh"
              class="w-64 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary disabled:bg-autobot-bg-tertiary disabled:text-autobot-text-tertiary"
            >
              <option value="10">{{ $t('settings.generalSettings.10Seconds') }}</option>
              <option value="30">{{ $t('settings.generalSettings.30Seconds') }}</option>
              <option value="60">{{ $t('settings.generalSettings.1Minute') }}</option>
              <option value="120">{{ $t('settings.generalSettings.2Minutes') }}</option>
              <option value="300">{{ $t('settings.generalSettings.5Minutes') }}</option>
            </select>
          </div>
        </div>

        <!-- Save Button -->
        <div class="mt-8 pt-6 border-t border-autobot-border flex justify-end">
          <button
            @click="saveAllSettings"
            class="px-6 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors flex items-center gap-2 disabled:opacity-50"
            :disabled="saving || !loaded"
          >
            <svg v-if="saving" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
            </svg>
            {{ saving ? $t('settings.generalSettings.saving') : $t('settings.generalSettings.saveChanges') }}
          </button>
        </div>
      </div>

      <!-- NTP / Time Sync Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between mb-6">
          <div>
            <h2 class="text-lg font-semibold">{{ $t('settings.generalSettings.fleetTimeSynchronization') }}</h2>
            <p class="text-sm text-autobot-text-tertiary mt-1">
              {{ $t('settings.generalSettings.configureNTPServersAnd') }}
            </p>
          </div>
          <button
            @click="syncTimeToNodes"
            :disabled="syncing"
            class="px-5 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors flex items-center gap-2 disabled:opacity-50"
          >
            <svg v-if="syncing" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
            </svg>
            <svg v-else xmlns="http://www.w3.org/2000/svg" class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
            {{ syncing ? $t('settings.generalSettings.syncing') : $t('settings.generalSettings.syncAllNodes') }}
          </button>
        </div>

        <!-- NTP Servers textarea -->
        <div class="mb-6">
          <label class="block text-sm font-medium text-autobot-text-primary mb-1">
            {{ $t('settings.generalSettings.nTPServers') }}
            <span class="text-autobot-text-tertiary font-normal">{{ $t('settings.generalSettings.onePerLine') }}</span>
          </label>
          <textarea
            v-model="ntpServersText"
            rows="4"
            :placeholder="$t('settings.generalSettings.n0PoolNtpOrg1Pool')"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary font-mono text-sm"
          />
          <p class="text-xs text-autobot-text-tertiary mt-1">
            {{ $t('settings.generalSettings.serversAreTriedIn') }}
          </p>
        </div>

        <!-- Sync result -->
        <BaseAlert
          v-if="syncResult"
          :variant="syncResult.success ? 'success' : 'error'"
        >
          <div class="font-medium mb-1">{{ $t('settings.generalSettings.value0Value1NodePlural', { value0: syncResult.success ? $t('settings.generalSettings.syncComplete') : $t('settings.generalSettings.syncFailed'), value1: syncResult.node_count }, syncResult.node_count) }}</div>
          <div class="text-xs opacity-80">{{ syncResult.message }}</div>
          <details v-if="syncResult.output" class="mt-2">
            <summary class="cursor-pointer text-xs font-medium">{{ $t('settings.generalSettings.ansibleOutput') }}</summary>
            <pre class="mt-2 text-xs whitespace-pre-wrap font-mono opacity-80">{{ syncResult.output }}</pre>
          </details>
        </BaseAlert>
      </div>
      <!-- Setup Wizard Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between mb-4">
          <div>
            <h2 class="text-lg font-semibold">{{ $t('settings.generalSettings.setupWizard') }}</h2>
            <p class="text-sm text-autobot-text-tertiary mt-1">
              {{ $t('settings.generalSettings.runTheGuidedFleet') }}
            </p>
          </div>
          <span
            v-if="wizardStatus"
            :class="wizardStatus.completed
              ? 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
              : 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'"
            class="px-3 py-1 rounded-full text-xs font-medium whitespace-nowrap"
          >
            {{ wizardStatus.completed ? $t('settings.generalSettings.completed') : $t('settings.generalSettings.inProgress', { step: wizardStatus.current_step }) }}
          </span>
        </div>

        <div class="flex items-center gap-3">
          <button
            @click="launchWizard"
            class="px-5 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors flex items-center gap-2"
          >
            <svg xmlns="http://www.w3.org/2000/svg" class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                d="M13 10V3L4 14h7v7l9-11h-7z" />
            </svg>
            {{ wizardStatus?.completed ? $t('settings.generalSettings.viewWizard') : $t('settings.generalSettings.launchWizard') }}
          </button>
          <button
            @click="resetWizard"
            :disabled="wizardResetting"
            class="px-5 py-2 border border-autobot-border-strong text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-hover transition-colors flex items-center gap-2 disabled:opacity-50"
          >
            <svg v-if="wizardResetting" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
            </svg>
            <svg v-else xmlns="http://www.w3.org/2000/svg" class="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
            {{ wizardResetting ? $t('settings.generalSettings.resetting') : $t('settings.generalSettings.resetWizard') }}
          </button>
        </div>
      </div>
    </template>
  </div>
</template>
