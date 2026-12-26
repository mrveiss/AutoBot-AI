<script setup lang="ts">
import { BaseAlert, BaseSwitch } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * NotificationsSettings - Notification preferences
 *
 * Configure alert and notification settings.
 */

import { ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingConflictAlert from '@/components/common/SettingConflictAlert.vue'
import { fillFromSettings, listSettings, StaleSettingError, upsertSetting } from '@/utils/slmSettingsApi'

const { t } = useI18n()
const loading = ref(false)
/** The stored values are on screen; until then nothing can be saved over them (#22424). */
const loaded = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
/** The last save was refused: someone changed a setting since this panel loaded (#22424). */
const conflict = ref(false)

const DEFAULTS = {
  node_health_alerts: true,
  deployment_notifications: true,
  backup_completion_alerts: true,
  maintenance_reminders: false,
  security_alerts: true,
  performance_warnings: true,
  email_notifications: false,
  email_address: '',
}
const notifications = ref({ ...DEFAULTS })

async function fetchSettings(): Promise<void> {
  loading.value = true
  loaded.value = false
  error.value = null

  try {
    // #13140: canonical SLM client. A rejected session now surfaces as an
    // error (and clears the session) instead of being swallowed and leaving
    // the panel showing its hard-coded defaults.
    const data = await listSettings()
    notifications.value = { ...DEFAULTS }
    fillFromSettings(notifications.value, data)
    loaded.value = true
    conflict.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.notificationsSettings.failedToLoadSettings')
  } finally {
    loading.value = false
  }
}

async function saveSettings(): Promise<void> {
  saving.value = true
  error.value = null
  conflict.value = false
  success.value = null

  try {
    // #13140: the previous copy discarded every response, so a rejected write
    // still reported "Notification settings saved successfully".
    const failed: string[] = []
    for (const [key, value] of Object.entries(notifications.value)) {
      if (!(await upsertSetting(key, { value: String(value) }))) {
        failed.push(key)
      }
    }
    if (failed.length > 0) {
      throw new Error(t('settings.notificationsSettings.failedToSaveSettingsList', { keys: failed.join(', ') }))
    }
    success.value = t('settings.notificationsSettings.settingsSaved')
    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    if (e instanceof StaleSettingError) conflict.value = true
    else error.value = e instanceof Error ? e.message : t('settings.notificationsSettings.failedToSaveSettings')
  } finally {
    saving.value = false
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

      <!-- Alert Types -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 mb-6">
        <h2 class="text-lg font-semibold mb-6">{{ $t('settings.notificationsSettings.alertTypes') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mb-6">
          {{ $t('settings.notificationsSettings.chooseWhichTypesOf') }}
        </p>

        <div class="space-y-4">
          <div class="flex items-center justify-between py-3 border-b border-autobot-border-subtle">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.notificationsSettings.nodeHealthAlerts') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.notificationsSettings.getNotifiedWhenNodes') }}</p>
            </div>
            <BaseSwitch v-model="notifications.node_health_alerts" :label="$t('settings.notificationsSettings.nodeHealthAlerts')" />
          </div>

          <div class="flex items-center justify-between py-3 border-b border-autobot-border-subtle">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.notificationsSettings.deploymentNotifications') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.notificationsSettings.notificationsForDeploymentProgress') }}</p>
            </div>
            <BaseSwitch v-model="notifications.deployment_notifications" :label="$t('settings.notificationsSettings.deploymentNotifications')" />
          </div>

          <div class="flex items-center justify-between py-3 border-b border-autobot-border-subtle">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.notificationsSettings.backupCompletionAlerts') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.notificationsSettings.getNotifiedWhenBackups') }}</p>
            </div>
            <BaseSwitch v-model="notifications.backup_completion_alerts" :label="$t('settings.notificationsSettings.backupCompletionAlerts')" />
          </div>

          <div class="flex items-center justify-between py-3 border-b border-autobot-border-subtle">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.notificationsSettings.maintenanceReminders') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.notificationsSettings.remindersForScheduledMaintenance') }}</p>
            </div>
            <BaseSwitch v-model="notifications.maintenance_reminders" :label="$t('settings.notificationsSettings.maintenanceReminders')" />
          </div>

          <div class="flex items-center justify-between py-3 border-b border-autobot-border-subtle">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.notificationsSettings.securityAlerts') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.notificationsSettings.criticalSecurityNotifications') }}</p>
            </div>
            <BaseSwitch v-model="notifications.security_alerts" :label="$t('settings.notificationsSettings.securityAlerts')" />
          </div>

          <div class="flex items-center justify-between py-3">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.notificationsSettings.performanceWarnings') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.notificationsSettings.alertsForPerformanceDegradation') }}</p>
            </div>
            <BaseSwitch v-model="notifications.performance_warnings" :label="$t('settings.notificationsSettings.performanceWarnings')" />
          </div>
        </div>
      </div>

      <!-- Email Notifications -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <h2 class="text-lg font-semibold mb-6">{{ $t('settings.notificationsSettings.emailNotifications') }}</h2>

        <div class="space-y-4">
          <div class="flex items-center justify-between py-3 border-b border-autobot-border-subtle">
            <div>
              <p class="font-medium text-autobot-text-primary">{{ $t('settings.notificationsSettings.enableEmail') }}</p>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.notificationsSettings.sendNotificationsViaEmail') }}</p>
            </div>
            <BaseSwitch v-model="notifications.email_notifications" :label="$t('settings.notificationsSettings.enableEmail')" />
          </div>

          <div v-if="notifications.email_notifications" class="py-3">
            <label class="block text-sm font-medium text-autobot-text-primary mb-2">{{ $t('settings.notificationsSettings.emailAddress') }}</label>
            <input
              v-model="notifications.email_address"
              type="email"
              :placeholder="$t('settings.notificationsSettings.adminExampleCom')"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            />
          </div>
        </div>

        <!-- Save Button -->
        <div class="mt-6 pt-6 border-t border-autobot-border flex justify-end">
          <button
            @click="saveSettings"
            :disabled="saving || !loaded"
            class="px-6 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 flex items-center gap-2"
          >
            <svg v-if="saving" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
            </svg>
            {{ saving ? $t('settings.notificationsSettings.saving') : $t('settings.notificationsSettings.saveChanges') }}
          </button>
        </div>
      </div>
    </template>
  </div>
</template>
