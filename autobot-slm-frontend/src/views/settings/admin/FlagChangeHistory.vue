<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- FlagChangeHistory: who changed the enforcement mode, and when (#580, #17813). -->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BaseBadge,
  BaseCard,
  BaseSpinner,
  BaseTimeline,
  EmptyState,
  createDateFormatter,
  createRecencyFormatter,
  ownValue,
} from '@autobot/ui'
import {
  ENFORCEMENT_MODES,
  ENFORCEMENT_VARIANT,
  type EnforcementMode,
  type HistoryEntry,
} from '@/composables/useFeatureFlagsApi'

const NS = 'settings.featureFlags.changeHistory'
const { t, locale } = useI18n()

const props = defineProps<{ history: HistoryEntry[]; loading: boolean }>()

const entries = computed(() =>
  props.history.map((entry, index) => ({
    ...entry,
    id: String(index),
    status: ownValue(ENFORCEMENT_VARIANT, entry.mode, 'neutral'),
  })),
)

function modeLabel(mode: EnforcementMode): string {
  const keys: Record<EnforcementMode, string> = { disabled: 'modeDisabled', log_only: 'modeLogOnly', enforced: 'modeEnforced' }
  const key = ownValue(keys, mode, '')
  return key ? t(`${NS}.${key}`) : mode
}

function actionText(mode: EnforcementMode): string {
  const keys: Record<EnforcementMode, string> = { disabled: 'actionDisabled', log_only: 'actionLogOnly', enforced: 'actionEnforced' }
  return t(`${NS}.${ownValue(keys, mode, 'actionUpdated')}`)
}

const formatTimestamp = createDateFormatter({
  locale: () => locale.value,
  intl: { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' },
})

const formatAge = createRecencyFormatter({
  justNow: () => t(`${NS}.justNow`),
  locale: () => locale.value,
  maxUnit: 'day',
  olderThanMs: 30 * 86_400_000,
  older: formatTimestamp,
})
</script>

<template>
  <BaseCard :title="$t('settings.featureFlags.changeHistory.title')" :subtitle="$t('settings.featureFlags.changeHistory.description')">
    <div v-if="loading && !history.length" class="flex justify-center p-4"><BaseSpinner /></div>
    <EmptyState v-else-if="!history.length" :title="$t('settings.featureFlags.changeHistory.noChanges')" />
    <BaseTimeline v-else :items="entries" :label="$t('settings.featureFlags.changeHistory.title')" :format-time="formatTimestamp">
      <template #title="{ item }">
        <BaseBadge :variant="ownValue(ENFORCEMENT_VARIANT, item.mode, 'neutral')" size="sm" :label="modeLabel(item.mode)" />
      </template>
      <template #body="{ item }">
        <p class="m-0 mb-2 text-sm">{{ actionText(item.mode) }}</p>
        <div class="flex gap-5 text-xs text-autobot-text-tertiary">
          <span>{{ item.changed_by || $t('settings.featureFlags.changeHistory.system') }}</span>
          <span>{{ formatAge(item.timestamp) }}</span>
        </div>
      </template>
    </BaseTimeline>

    <div v-if="history.length" class="flex items-center gap-3 mt-4 text-xs text-autobot-text-tertiary" data-testid="mode-legend">
      <span>{{ $t('settings.featureFlags.changeHistory.modeLegend') }}</span>
      <BaseBadge v-for="mode in ENFORCEMENT_MODES" :key="mode" :variant="ENFORCEMENT_VARIANT[mode]" size="xs" :label="modeLabel(mode)" />
    </div>
  </BaseCard>
</template>
