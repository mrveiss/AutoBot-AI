<template>
  <BaseCard scrollable variant="bordered" size="md">
    <div class="activity-header">
      <h4>{{ $t('knowledge.stats.recentActivity.title') }}</h4>
      <div class="feed-filter-chips" role="group" :aria-label="$t('knowledge.stats.recentActivity.title')">
        <button
          v-for="chip in feedChips"
          :key="chip.value"
          class="feed-chip"
          :class="{ active: activeFeedFilter === chip.value }"
          @click="activeFeedFilter = chip.value"
        >
          {{ $t(chip.labelKey) }}
        </button>
      </div>
    </div>
    <div class="activity-timeline">
      <div v-for="activity in filteredActivities" :key="activity.id" class="activity-item">
        <div class="activity-icon" :class="activity.type">
          <Icon :name="getActivityIcon(activity.type)" />
        </div>
        <div class="activity-content">
          <p class="activity-description">{{ activity.description }}</p>
          <p class="activity-time">{{ formatTimeAgo(activity.timestamp) }}</p>
        </div>
      </div>
      <EmptyState
        v-if="filteredActivities.length === 0"
        icon="clock"
        :message="$t('knowledge.stats.noRecentActivity')"
      />
    </div>
  </BaseCard>
</template>

<script setup lang="ts">
import { BaseCard, createRecencyFormatter, ownValue } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Recent Activity Panel Component
 *
 * Displays a timeline of recent knowledge base activities with All/Created/Updated
 * filter chips. Wired into KnowledgeHealthAnalytics.vue (#11562).
 *
 * Issue #184: Split oversized Vue components
 * Issue #11562: Wire in orphaned stats subpanels
 */
import type { IconName } from '@/components/ui/Icon.vue'
import Icon from '@/components/ui/Icon.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'

const { t, locale } = useI18n()
const formatTimeAgo = createRecencyFormatter({ justNow: () => t('common.justNow'), locale: () => locale.value, invalidText: '—' })

interface Activity {
  id: string | number
  type: 'created' | 'updated'
  description: string
  timestamp: Date | string
}

interface Props {
  activities: Activity[]
}

const props = defineProps<Props>()

type FeedFilter = 'all' | 'created' | 'updated'
const activeFeedFilter = ref<FeedFilter>('all')

const feedChips: { value: FeedFilter; labelKey: string }[] = [
  { value: 'all', labelKey: 'knowledge.health.feedAll' },
  { value: 'created', labelKey: 'knowledge.health.feedCreated' },
  { value: 'updated', labelKey: 'knowledge.health.feedUpdated' }
]

const filteredActivities = computed(() => {
  if (activeFeedFilter.value === 'all') return props.activities
  return props.activities.filter(a => a.type === activeFeedFilter.value)
})

const getActivityIcon = (type: string): IconName => {
  const icons: Record<string, IconName> = {
    created: 'plus-circle',
    updated: 'edit'
  }
  return ownValue(icons, type, 'circle')
}
</script>

<style scoped>
/* Issue #704: Migrated to CSS design tokens */
.activity-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-4);
  flex-wrap: wrap;
  gap: var(--spacing-3);
}

.activity-header h4 {
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin: 0;
}

.feed-filter-chips {
  display: flex;
  gap: var(--spacing-2);
  flex-wrap: wrap;
}

.feed-chip {
  padding: var(--spacing-1) var(--spacing-3);
  border-radius: var(--radius-full);
  border: 1px solid var(--border-default);
  background: var(--bg-secondary);
  color: var(--text-secondary);
  font-size: var(--text-xs);
  font-weight: var(--font-medium);
  cursor: pointer;
  transition: var(--transition-all);
}

.feed-chip:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.feed-chip.active {
  background: var(--color-primary);
  color: var(--text-on-primary);
  border-color: var(--color-primary);
}

.activity-timeline {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
  max-height: 300px;
  overflow-y: auto;
}

.activity-item {
  display: flex;
  gap: var(--spacing-4);
  padding: var(--spacing-3);
  background: var(--bg-secondary);
  border-radius: var(--radius-md);
}

.activity-icon {
  width: 2rem;
  height: 2rem;
  border-radius: var(--radius-full);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-on-primary);
  font-size: var(--text-sm);
}

.activity-icon.created { background: var(--color-success); }
.activity-icon.updated { background: var(--color-info); }

.activity-content { flex: 1; }

.activity-description {
  font-size: var(--text-sm);
  color: var(--text-primary);
  margin-bottom: var(--spacing-1);
}

.activity-time {
  font-size: var(--text-xs);
  color: var(--text-secondary);
}

@media (max-width: 768px) {
  .activity-header {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
