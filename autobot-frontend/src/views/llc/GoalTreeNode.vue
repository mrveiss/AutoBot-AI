<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

// Content of one row of the goal tree. Nesting, open state, keyboard and ARIA are the kit
// BaseTree (#23405); this is its `node` slot.
import { useI18n } from 'vue-i18n'
import { goalStatusBadgeClass } from '@/composables/llc/llcStatus'
import { useWorkItemLabels } from '@/composables/useWorkItemLabels'
import type { components } from '@/types/generated/api'

type Schemas = components['schemas']

/** A goal as GET /api/llc/goals sends it, plus what the page adds to it. */
export interface Goal {
  id: string
  title: string
  level: Schemas['GoalLevel']
  status: Schemas['GoalStatus']
  owner_agent_id: string | null
  children: Goal[]
  linked_items?: Schemas['WorkItemSummaryResponse'][]
  loading_items?: boolean
  items_failed?: boolean
}

// `owner` is the owning agent's name; a goal whose owner cannot be named shows none.
defineProps<{ goal: Goal; owner?: string }>()
const { t } = useI18n()
const { goalStatusLabel, goalLevelLabel } = useWorkItemLabels()

const levelBadgeClass = (level: string) => {
  if (level === 'vision') return 'bg-purple-100 text-purple-700'
  if (level === 'mission') return 'bg-blue-100 text-blue-700'
  if (level === 'objective') return 'bg-indigo-50 text-indigo-600'
  return 'bg-autobot-bg-tertiary text-autobot-text-secondary'
}
</script>

<template>
  <span class="flex flex-1 min-w-0 items-center gap-2 py-1">
    <span class="text-xs font-semibold px-1.5 py-0.5 rounded" :class="levelBadgeClass(goal.level)" data-testid="goal-level">
      {{ goalLevelLabel(goal.level) }}
    </span>
    <span class="flex-1 text-sm font-medium text-autobot-text-primary">{{ goal.title }}</span>
    <span v-if="owner" class="text-xs text-autobot-text-muted" data-testid="goal-owner">{{ owner }}</span>
    <span class="text-xs px-1.5 py-0.5 rounded" :class="goalStatusBadgeClass(goal.status)" data-testid="goal-status">
      {{ goalStatusLabel(goal.status) }}
    </span>
    <span v-if="goal.linked_items?.length" class="text-xs bg-autobot-bg-tertiary text-autobot-text-secondary px-1.5 py-0.5 rounded" data-testid="goal-item-count">
      {{ t('llc.goals.itemCount', { count: goal.linked_items.length }) }}
    </span>
  </span>
</template>
