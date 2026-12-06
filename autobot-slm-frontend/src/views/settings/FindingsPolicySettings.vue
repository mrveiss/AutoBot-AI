<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<script setup lang="ts">
import { BaseAlert, BaseButton, BaseSwitch } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * FindingsPolicySettings - SLM operator panel for Company OS findings policy
 *
 * Reads/writes the SLM setting key `llc.findings_policy` (stored as a
 * JSON string: {enabled: bool, min_severity: str, require_approval_to_promote: bool,
 * run_on_index: bool, verify_batch_size: int}) via the SLM settings API,
 * using the shared `useSlmJsonSetting` fetch/save composable (#11359).
 * Issue #11271 P3.
 */

import { onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSlmJsonSetting } from '@/composables/useSlmJsonSetting'

interface FindingsPolicyPayload {
  enabled: boolean
  min_severity: 'high' | 'medium' | 'low'
  require_approval_to_promote: boolean
  run_on_index: boolean
  verify_batch_size: number
}

const KEY = 'llc.findings_policy'
const { t } = useI18n()
const { saving, saved, conflict, load: loadJson, save: saveJson } = useSlmJsonSetting<FindingsPolicyPayload>(KEY)
const policy = reactive({
  enabled: false,
  min_severity: 'medium' as 'high' | 'medium' | 'low',
  require_approval_to_promote: false,
  run_on_index: false,
  verify_batch_size: 10,
})
const error = ref<string | null>(null)

async function load(): Promise<void> {
  error.value = null
  try {
    const parsed = await loadJson()
    if (parsed) {
      policy.enabled = Boolean(parsed.enabled ?? false)
      policy.min_severity = (parsed.min_severity ?? 'medium') as 'high' | 'medium' | 'low'
      policy.require_approval_to_promote = Boolean(parsed.require_approval_to_promote ?? false)
      policy.run_on_index = Boolean(parsed.run_on_index ?? false)
      policy.verify_batch_size = Number(parsed.verify_batch_size ?? 10)
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.findingsPolicySettings.failedToLoadFindingsPolicy')
  }
}

async function save(): Promise<void> {
  error.value = null
  try {
    const ok = await saveJson(
      {
        enabled: policy.enabled,
        min_severity: policy.min_severity,
        require_approval_to_promote: policy.require_approval_to_promote,
        run_on_index: policy.run_on_index,
        verify_batch_size: policy.verify_batch_size,
      },
      'Company OS findings policy',
    )
    if (!ok && !conflict.value) {
      error.value = t('settings.findingsPolicySettings.failedToSaveFindingsPolicy')
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.findingsPolicySettings.failedToSaveFindingsPolicy')
  }
}

onMounted(load)
</script>

<template>
  <div class="p-6">
    <div class="bg-white rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-lg font-semibold text-autobot-text-primary mb-2">{{ $t('settings.findingsPolicySettings.findingsPolicy') }}</h2>
      <p class="text-sm text-autobot-text-tertiary mb-6">
        {{ $t('settings.findingsPolicySettings.controlsHowCompanyOS') }}
      </p>

      <BaseAlert v-if="error" variant="error" class="mb-4" :message="error" />
      <BaseAlert v-if="conflict" variant="warning" class="mb-4" :message="$t('settings.settingConflict.message')">
        <template #actions>
          <BaseButton size="sm" data-test="reload-policy" @click="load">{{ $t('settings.settingConflict.reload') }}</BaseButton>
        </template>
      </BaseAlert>
      <BaseAlert v-if="saved" variant="success" class="mb-4" :message="$t('settings.findingsPolicySettings.policySavedSuccessfully')" />

      <div class="space-y-6">
        <!-- Enabled -->
        <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
          <div>
            <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.findingsPolicySettings.enableFindingsPolicy') }}</label>
            <p class="text-xs text-autobot-text-tertiary mt-1">
              {{ $t('settings.findingsPolicySettings.whenDisabledNoFindings') }}
            </p>
          </div>
          <BaseSwitch v-model="policy.enabled" :label="$t('settings.findingsPolicySettings.enableFindingsPolicy')" data-test="toggle-enabled" />
        </div>

        <!-- Minimum severity -->
        <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
          <div>
            <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.findingsPolicySettings.minimumSeverity') }}</label>
            <p class="text-xs text-autobot-text-tertiary mt-1">
              {{ $t('settings.findingsPolicySettings.onlyFindingsAtOr') }}
            </p>
          </div>
          <select
            v-model="policy.min_severity"
            class="px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
            data-test="select-min-severity"
          >
            <option value="high">{{ $t('settings.findingsPolicySettings.high') }}</option>
            <option value="medium">{{ $t('settings.findingsPolicySettings.medium') }}</option>
            <option value="low">{{ $t('settings.findingsPolicySettings.low') }}</option>
          </select>
        </div>

        <!-- Require approval to promote -->
        <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
          <div>
            <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.findingsPolicySettings.requireApprovalToPromote') }}</label>
            <p class="text-xs text-autobot-text-tertiary mt-1">
              {{ $t('settings.findingsPolicySettings.whenEnabledFindingsRequire') }}
            </p>
          </div>
          <BaseSwitch v-model="policy.require_approval_to_promote" :label="$t('settings.findingsPolicySettings.requireApprovalToPromote')" data-test="toggle-require-approval" />
        </div>

        <!-- Run on index -->
        <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
          <div>
            <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.findingsPolicySettings.runOnIndex') }}</label>
            <p class="text-xs text-autobot-text-tertiary mt-1">
              {{ $t('settings.findingsPolicySettings.automaticallyTriggerFindings') }}
            </p>
          </div>
          <BaseSwitch v-model="policy.run_on_index" :label="$t('settings.findingsPolicySettings.runOnIndex')" data-test="toggle-run-on-index" />
        </div>

        <!-- Verify batch size -->
        <div class="flex items-center justify-between">
          <div>
            <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.findingsPolicySettings.verifyBatchSize') }}</label>
            <p class="text-xs text-autobot-text-tertiary mt-1">
              {{ $t('settings.findingsPolicySettings.numberOfFindingsProcessed') }}
            </p>
          </div>
          <input
            v-model.number="policy.verify_batch_size"
            type="number"
            min="1"
            class="w-32 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
            data-test="input-verify-batch-size"
          />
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
          {{ saving ? $t('settings.findingsPolicySettings.saving') : $t('settings.findingsPolicySettings.savePolicy') }}
        </button>
      </div>
    </div>
  </div>
</template>
