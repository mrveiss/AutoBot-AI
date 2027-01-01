<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- EnforcementModeSelector: the installation-wide access control mode (#580, #17813). -->
<script setup lang="ts">
import { BaseAlert, BaseBadge, BaseCard, BaseSpinner } from '@autobot/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ENFORCEMENT_MODES, type EnforcementMode } from '@/composables/useFeatureFlagsApi'

const NS = 'settings.featureFlags.modeSelector'
const { t } = useI18n()

const props = defineProps<{ currentMode: EnforcementMode; loading: boolean }>()
const emit = defineEmits<{ (e: 'update:mode', mode: EnforcementMode): void }>()

const pendingMode = ref<EnforcementMode | null>(null)
const NAMES: Record<EnforcementMode, string> = { disabled: 'Disabled', log_only: 'LogOnly', enforced: 'Enforced' }

const options = computed(() =>
  ENFORCEMENT_MODES.map((value) => ({
    value,
    label: t(`${NS}.mode${NAMES[value]}`),
    description: t(`${NS}.mode${NAMES[value]}Desc`),
    details: [1, 2, 3].map((n) => t(`${NS}.mode${NAMES[value]}Detail${n}`)),
  })),
)

function selectMode(mode: EnforcementMode): void {
  if (mode === props.currentMode || props.loading) return
  pendingMode.value = mode
  emit('update:mode', mode)
}
</script>

<template>
  <BaseCard :title="$t('settings.featureFlags.modeSelector.title')" :subtitle="$t('settings.featureFlags.modeSelector.description')">
    <div class="space-y-2">
      <button
        v-for="option in options"
        :key="option.value"
        type="button"
        class="w-full text-left p-4 rounded-lg border transition-colors hover:bg-autobot-bg-hover disabled:opacity-60"
        :class="currentMode === option.value ? 'border-autobot-primary' : 'border-autobot-border'"
        :aria-pressed="currentMode === option.value"
        :disabled="loading"
        :data-testid="`enforcement-mode-${option.value}`"
        @click="selectMode(option.value)"
      >
        <span class="flex items-center gap-2 font-semibold text-autobot-text-primary">
          {{ option.label }}
          <BaseBadge v-if="currentMode === option.value" variant="primary" size="sm">
            {{ $t('settings.featureFlags.modeSelector.current') }}
          </BaseBadge>
          <BaseSpinner v-if="loading && pendingMode === option.value" />
        </span>
        <span class="block text-sm text-autobot-text-secondary mt-1">{{ option.description }}</span>
        <span class="flex flex-wrap gap-4 mt-2 text-xs text-autobot-text-tertiary">
          <span v-for="detail in option.details" :key="detail">{{ detail }}</span>
        </span>
      </button>
    </div>

    <BaseAlert
      v-if="currentMode === 'enforced'"
      variant="warning"
      class="mt-4"
      :title="$t('settings.featureFlags.modeSelector.warningTitle')"
      :message="$t('settings.featureFlags.modeSelector.warningDesc')"
    />
    <BaseAlert
      v-if="currentMode === 'log_only'"
      variant="info"
      class="mt-4"
      :title="$t('settings.featureFlags.modeSelector.infoTitle')"
      :message="$t('settings.featureFlags.modeSelector.infoDesc')"
    />
  </BaseCard>
</template>
