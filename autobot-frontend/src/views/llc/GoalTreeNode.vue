<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

// Content of one row of the goal tree. Nesting, open state, keyboard and ARIA are the kit
// BaseTree (#23405); this is its `node` slot.
import { useI18n } from 'vue-i18n'

export interface Goal {
  id: string
  title: string
  // #9724: optional — the flat rows from GET /api/llc/goals carry neither
  level?: 'company' | 'team' | 'agent'
  status: 'active' | 'paused' | 'done' | 'cancelled'
  owner?: string | null
  linked_item_count: number
  children: Goal[]
  linked_items?: { id: string; title: string; status: string; identifier: string }[]
  loading_items?: boolean
}

defineProps<{ goal: Goal }>()
const { t } = useI18n()

const levelBadgeClass = (level?: string) => {
  if (level === 'company') return 'bg-purple-100 text-purple-700'
  if (level === 'team') return 'bg-blue-100 text-blue-700'
  return 'bg-autobot-bg-tertiary text-autobot-text-secondary'
}

const statusBadgeClass = (status: string) => {
  if (status === 'active') return 'bg-green-100 text-green-700'
  if (status === 'done') return 'bg-autobot-bg-tertiary text-autobot-text-muted'
  if (status === 'paused') return 'bg-yellow-100 text-yellow-700'
  return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
}
</script>

<template>
  <span class="flex flex-1 min-w-0 items-center gap-2 py-1">
    <span class="text-xs font-semibold px-1.5 py-0.5 rounded" :class="levelBadgeClass(goal.level)">
      {{ goal.level }}
    </span>
    <span class="flex-1 text-sm font-medium text-autobot-text-primary">{{ goal.title }}</span>
    <span v-if="goal.owner" class="text-xs text-autobot-text-muted">{{ goal.owner }}</span>
    <span class="text-xs px-1.5 py-0.5 rounded" :class="statusBadgeClass(goal.status)">
      {{ goal.status }}
    </span>
    <span v-if="goal.linked_item_count > 0" class="text-xs bg-indigo-50 text-indigo-600 px-1.5 py-0.5 rounded">
      {{ t('llc.goals.itemCount', { count: goal.linked_item_count }) }}
    </span>
  </span>
</template>
