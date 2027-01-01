<template>
  <div class="flag-change-history">
    <div class="section-header">
      <h3><Icon name="history" /> {{ $t('featureFlags.changeHistory.title') }}</h3>
      <p class="description">
        {{ $t('featureFlags.changeHistory.description') }}
      </p>
    </div>

    <!-- Loading State -->
    <div v-if="loading && !history.length" class="loading-state">
      <LoadingSpinner />
    </div>

    <!-- Empty State -->
    <div v-else-if="!history.length" class="empty-state">
      <div class="empty-icon">
        <Icon name="clock" />
      </div>
      <h4>{{ $t('featureFlags.changeHistory.noChanges') }}</h4>
      <p>{{ $t('featureFlags.changeHistory.noChanges') }}</p>
    </div>

    <!-- History Timeline -->
    <BaseTimeline
      v-else
      :items="entries"
      :label="$t('featureFlags.changeHistory.title')"
      :format-time="formatTimestamp"
      :style="{ '--aui-timeline-marker': '2.5rem' }"
    >
      <template #marker="{ item }">
        <Icon :name="getModeIcon(item.mode)" />
      </template>
      <template #title="{ item }">
        <BaseBadge :variant="ownValue(MODE_VARIANT, item.mode, 'neutral')" size="sm" :label="getModeLabel(item.mode)" />
      </template>
      <template #body="{ item }">
        <p class="m-0 mb-2 text-sm">{{ getActionText(item.mode) }}</p>
        <div class="flex gap-5 text-xs text-autobot-text-tertiary">
          <span class="flex items-center gap-1">
            <Icon name="user" />
            {{ item.changed_by || t('featureFlags.changeHistory.system') }}
          </span>
          <span>{{ formatRelativeTime(item.timestamp) }}</span>
        </div>
      </template>
    </BaseTimeline>

    <!-- Legend -->
    <div class="legend" v-if="history.length">
      <span class="legend-title">{{ t('featureFlags.changeHistory.modeLegend') }}</span>
      <div class="legend-items">
        <BaseBadge
          v-for="mode in MODES"
          :key="mode"
          :variant="MODE_VARIANT[mode]"
          size="xs"
          :label="getModeLabel(mode)"
        />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import type { IconName } from '@/components/ui/Icon.vue'
import Icon from '@/components/ui/Icon.vue'
import { useI18n } from 'vue-i18n';
import type { EnforcementMode } from '@/utils/FeatureFlagsApiClient';
import LoadingSpinner from '@/components/ui/LoadingSpinner.vue';
import { createDateFormatter } from '@/utils/formatHelpers'
import { BaseBadge, BaseTimeline, createRecencyFormatter, ownValue } from '@autobot/ui'
import type { TimelineStatus } from '@autobot/ui'
import { computed } from 'vue'

const { t, locale } = useI18n();

interface HistoryEntry {
  timestamp: string;
  mode: EnforcementMode;
  changed_by: string;
}

const props = defineProps<{
  history: HistoryEntry[];
  loading: boolean;
}>();

const MODES: EnforcementMode[] = ['disabled', 'log_only', 'enforced'];
const MODE_VARIANT: Record<EnforcementMode, 'neutral' | 'warning' | 'success'> = {
  disabled: 'neutral',
  log_only: 'warning',
  enforced: 'success',
};
const MODE_STATUS: Record<EnforcementMode, TimelineStatus> = {
  disabled: 'neutral',
  log_only: 'warning',
  enforced: 'success',
};

const entries = computed(() =>
  props.history.map((entry, index) => ({ ...entry, id: String(index), status: MODE_STATUS[entry.mode] })),
);

// Methods
const getModeLabel = (mode: EnforcementMode) => {
  const labels: Record<EnforcementMode, string> = {
    disabled: t('featureFlags.changeHistory.modeDisabled'),
    log_only: t('featureFlags.changeHistory.modeLogOnly'),
    enforced: t('featureFlags.changeHistory.modeEnforced'),
  };
  return ownValue(labels, mode, mode);
};

const getModeIcon = (mode: EnforcementMode): IconName => {
  const icons: Record<EnforcementMode, IconName> = {
    disabled: 'ban',
    log_only: 'clipboard-list',
    enforced: 'shield-alt',
  };
  return ownValue(icons, mode, 'question-circle');
};

const getActionText = (mode: EnforcementMode) => {
  const texts: Record<EnforcementMode, string> = {
    disabled: t('featureFlags.changeHistory.actionDisabled'),
    log_only: t('featureFlags.changeHistory.actionLogOnly'),
    enforced: t('featureFlags.changeHistory.actionEnforced'),
  };
  return ownValue(texts, mode, t('featureFlags.changeHistory.actionUpdated'));
};

const formatTimestamp = createDateFormatter({ locale: () => locale.value, intl: { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' } });

const formatRelativeTime = createRecencyFormatter({
  justNow: () => t('featureFlags.changeHistory.justNow'),
  locale: () => locale.value,
  maxUnit: 'day',
  olderThanMs: 30 * 86_400_000,
  older: formatTimestamp,
});
</script>

<style scoped>
.flag-change-history {
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  padding: var(--spacing-6);
}

.section-header {
  margin-bottom: var(--spacing-6);
}

.section-header h3 {
  margin: var(--spacing-0) var(--spacing-0) var(--spacing-2);
  font-size: var(--text-base);
  font-weight: 600;
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: var(--spacing-2-5);
}

.section-header h3 .icon {
  color: var(--color-primary);
}

.section-header .description {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  color: var(--text-tertiary);
}

/* Loading & Empty States */
.loading-state,
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: var(--spacing-10);
  color: var(--text-tertiary);
}

.empty-icon {
  width: 64px;
  height: 64px;
  border-radius: 50%;
  background: var(--bg-tertiary);
  color: var(--text-muted);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--text-2xl);
  margin-bottom: var(--spacing-4);
}

.empty-state h4 {
  margin: var(--spacing-0) var(--spacing-0) var(--spacing-2);
  font-size: var(--text-base);
  font-weight: 600;
  color: var(--text-primary);
}

.empty-state p {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

/* Legend */
.legend {
  margin-top: var(--spacing-6);
  padding-top: var(--spacing-5);
  border-top: 1px solid var(--border-default);
  display: flex;
  align-items: center;
  gap: var(--spacing-5);
}

.legend-title {
  font-size: var(--text-sm);
  color: var(--text-tertiary);
}

.legend-items {
  display: flex;
  gap: var(--spacing-4);
}

/* Responsive */
@media (max-width: 600px) {
  .legend {
    flex-direction: column;
    align-items: flex-start;
    gap: var(--spacing-3);
  }
}
</style>
