<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

import { ref, onMounted } from 'vue'
import { BaseAlert, BaseTree } from '@autobot/ui'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import { useI18n } from 'vue-i18n'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { useLlcCompanyContext } from '@/composables/llc/useLlcCompanyContext'
import { useWorkItemLabels } from '@/composables/useWorkItemLabels'
import { buildTreeFromParent } from '@/composables/llc/useLlcTree'
import GoalTreeNode from './GoalTreeNode.vue'
import type { Goal } from './GoalTreeNode.vue'

const logger = createLogger('GoalTree')
const api = useApiClient()
const { t } = useI18n()
const { resolveCompanyId } = useLlcCompanyContext()
const { workItemStatusLabel } = useWorkItemLabels()

const goals = ref<Goal[]>([])
const isLoading = ref(false)
const error = ref<string | null>(null)
const selectedGoal = ref<Goal | null>(null)
const expanded = ref(new Set<string>())

const goalKey = (goal: Goal): string => goal.id
const goalTitle = (goal: Goal): string => goal.title
// Choosing a goal, not the tree, decides the highlight: choosing it again clears it.
const keepSelection = (): void => {}

// Flat goal row returned by GET /api/llc/goals?company_id=.
interface FlatGoal {
  id: string
  parent_goal_id: string | null
  title: string
  status: string
}

function toGoalNode(g: FlatGoal): Goal {
  return {
    id: g.id,
    title: g.title,
    status: g.status as Goal['status'],
    linked_item_count: 0,
    children: [],
  }
}

async function fetchGoals() {
  isLoading.value = true
  error.value = null
  try {
    const cid = await resolveCompanyId()
    if (!cid) {
      goals.value = []
      return
    }
    // No /goals/tree route — fetch flat goals and assemble the tree client-side
    // from parent_goal_id (#9861).
    const flat = await api.get<FlatGoal[]>(`/api/llc/goals?company_id=${cid}`)
    goals.value = buildTreeFromParent(flat ?? [], 'id', 'parent_goal_id', toGoalNode)
    expanded.value = new Set(goals.value.map(goalKey))
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : String(err)
    logger.error('Failed to fetch goal tree:', msg)
    error.value = msg
  } finally {
    isLoading.value = false
  }
}

async function selectGoal(goal: Goal) {
  if (selectedGoal.value?.id === goal.id) {
    selectedGoal.value = null
    return
  }
  selectedGoal.value = goal
  if (!goal.linked_items && goal.linked_item_count > 0) {
    goal.loading_items = true
    try {
      // GH#9851: backend route is /tasks and returns an array directly.
      const resp = await api.get<NonNullable<Goal['linked_items']>>(`/api/llc/goals/${goal.id}/tasks`)
      goal.linked_items = resp ?? []
    } catch (err: unknown) {
      logger.error('Failed to fetch goal items', err)
      goal.linked_items = []
    } finally {
      goal.loading_items = false
    }
  }
}

const itemStatusColor = (status: string) => {
  if (status === 'done') return 'text-green-600'
  if (status === 'in_progress') return 'text-blue-600'
  if (status === 'blocked') return 'text-autobot-error'
  return 'text-autobot-text-muted'
}

onMounted(fetchGoals)
</script>

<template>
  <div class="p-4 max-w-5xl mx-auto">
    <h1 class="text-2xl font-bold text-autobot-text-primary mb-6">{{ t('llc.goals.title') }}</h1>

    <BaseAlert v-if="error" variant="error" class="mb-4" :message="error">
      <template #actions>
        <button class="underline" @click="fetchGoals">{{ t('llc.goals.retry') }}</button>
      </template>
    </BaseAlert>

    <div v-if="isLoading" class="text-center py-12 text-autobot-text-muted">{{ t('llc.goals.loading') }}</div>

    <ListEmptyState v-else-if="goals.length === 0 && !error" icon="bullseye" :title="t('llc.goals.empty')" :message="t('llc.goals.emptyHint')" data-testid="goals-empty" />

    <BaseTree
      v-else-if="goals.length"
      v-model:expanded="expanded"
      :selected="selectedGoal?.id ?? null"
      :items="goals"
      :label="t('llc.goals.title')"
      :get-key="goalKey"
      :get-label="goalTitle"
      class="[--aui-tree-indent:1.25rem]"
      @update:selected="keepSelection"
      @activate="selectGoal"
    >
      <template #node="{ item }">
        <GoalTreeNode :goal="item" />
      </template>
    </BaseTree>

    <!-- Linked Work Items Panel -->
    <transition name="fade">
      <div
        v-if="selectedGoal"
        class="mt-6 bg-autobot-bg-elevated rounded-lg border border-autobot-border p-4"
      >
        <div class="flex items-center justify-between mb-3">
          <h2 class="text-base font-semibold text-autobot-text-primary">
            {{ t('llc.goals.linkedItemsFor') }} <span class="text-indigo-600">{{ selectedGoal.title }}</span>
          </h2>
          <button class="text-autobot-text-muted hover:text-autobot-text-secondary text-sm" @click="selectedGoal = null">✕</button>
        </div>

        <div v-if="selectedGoal.loading_items" class="text-sm text-autobot-text-muted">{{ t('llc.goals.loadingItems') }}</div>
        <div v-else-if="!selectedGoal.linked_items || selectedGoal.linked_items.length === 0" class="text-sm text-autobot-text-muted">
          {{ t('llc.goals.noLinkedItems') }}
        </div>
        <ul v-else class="space-y-1">
          <li
            v-for="item in selectedGoal.linked_items"
            :key="item.id"
            class="flex items-center justify-between text-sm py-1 border-b border-autobot-border-subtle last:border-0"
          >
            <span class="text-autobot-text-primary">
              <span class="text-xs text-autobot-text-muted mr-1">{{ item.identifier }}</span>
              {{ item.title }}
            </span>
            <span class="text-xs font-medium" :class="itemStatusColor(item.status)">{{ workItemStatusLabel(item.status) }}</span>
          </li>
        </ul>
      </div>
    </transition>
  </div>
</template>

<style scoped>
.fade-enter-active, .fade-leave-active { transition: opacity 0.2s; }
.fade-enter-from, .fade-leave-to { opacity: 0; }
</style>
