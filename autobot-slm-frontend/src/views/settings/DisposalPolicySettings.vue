<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<script setup lang="ts">
import { BaseAlert, BaseButton, BaseSwitch } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * DisposalPolicySettings - SLM operator panel for project disposal policy
 *
 * Reads/writes the SLM setting key `llc.project_disposal_policy` (stored as a
 * JSON string: {retention_days: int, require_approval: bool}) via the SLM
 * settings API, using the shared `useSlmJsonSetting` fetch/save composable
 * (#11359). Issue #11129 P2.
 */

import { onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSlmJsonSetting } from '@/composables/useSlmJsonSetting'

interface DisposalPolicyPayload {
  retention_days: number
  require_approval: boolean
}

const { t } = useI18n()
const KEY = 'llc.project_disposal_policy'
const { saving, saved, conflict, load: loadJson, save: saveJson } = useSlmJsonSetting<DisposalPolicyPayload>(KEY)
const policy = reactive({ retention_days: 0, require_approval: false })
const error = ref<string | null>(null)

async function load(): Promise<void> {
  error.value = null
  try {
    const parsed = await loadJson()
    if (parsed) {
      policy.retention_days = Number(parsed.retention_days ?? 0)
      policy.require_approval = Boolean(parsed.require_approval ?? false)
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.disposalPolicySettings.failedToLoadDisposalPolicy')
  }
}

async function save(): Promise<void> {
  error.value = null
  try {
    const ok = await saveJson(
      { retention_days: policy.retention_days, require_approval: policy.require_approval },
      'Company OS project disposal policy',
    )
    if (!ok && !conflict.value) {
      error.value = t('settings.disposalPolicySettings.failedToSaveDisposalPolicy')
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.disposalPolicySettings.failedToSaveDisposalPolicy')
  }
}

onMounted(load)
</script>

<template>
  <div class="p-6">
    <div class="bg-white rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-lg font-semibold text-autobot-text-primary mb-2">{{ $t('settings.disposalPolicySettings.projectDisposalPolicy') }}</h2>
      <p class="text-sm text-autobot-text-tertiary mb-6">{{ $t('settings.disposalPolicySettings.controlsHowCompanyOSProjectsAre') }}</p>

      <BaseAlert v-if="error" variant="error" class="mb-4" :message="error" />
      <BaseAlert v-if="conflict" variant="warning" class="mb-4" :message="$t('settings.settingConflict.message')">
        <template #actions>
          <BaseButton size="sm" data-test="reload-policy" @click="load">{{ $t('settings.settingConflict.reload') }}</BaseButton>
        </template>
      </BaseAlert>
      <BaseAlert v-if="saved" variant="success" class="mb-4" :message="$t('settings.disposalPolicySettings.policySavedSuccessfully')" />

      <div class="space-y-6">
        <!-- Retention period -->
        <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
          <div>
            <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.disposalPolicySettings.retentionPeriodDays') }}</label>
            <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.disposalPolicySettings.howManyDaysAnArchivedProject') }}</p>
          </div>
          <input
            v-model.number="policy.retention_days"
            type="number"
            min="0"
            class="w-32 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
          />
        </div>

        <!-- Require approval -->
        <div class="flex items-center justify-between">
          <div>
            <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.disposalPolicySettings.requireSecondPairOfEyesApproval') }}</label>
            <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.disposalPolicySettings.whenEnabledDisposalCreatesAnApproval') }}</p>
          </div>
          <BaseSwitch v-model="policy.require_approval" :label="$t('settings.disposalPolicySettings.requireSecondPairOfEyesApproval')" />
        </div>
      </div>

      <!-- Save Button -->
      <div class="mt-8 pt-6 border-t border-autobot-border flex justify-end">
        <button
          data-test="save-policy"
          :disabled="saving"
          class="px-6 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors flex items-center gap-2 disabled:opacity-50"
          @click="save"
        >
          <svg v-if="saving" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
          </svg>
          {{ saving ? $t('settings.disposalPolicySettings.saving') : $t('settings.disposalPolicySettings.savePolicy') }}
        </button>
      </div>
    </div>
  </div>
</template>
