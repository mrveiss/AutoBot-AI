<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

// Content of one row of the company tree. Nesting, open state, keyboard and ARIA are the kit
// BaseTree (#23405); this is its `node` slot.
import { useI18n } from 'vue-i18n'
import { companyStatusColor } from '@/composables/llc/llcStatus'
import Icon from '@/components/ui/Icon.vue'

export interface CompanyNode {
  id: string
  name: string
  /** The server's `llc_status`, as it was sent. */
  status: string
  budget_spent: number
  budget_total: number
  // #9724: optional — the company-tree endpoint does not expose it (#9861)
  agent_count?: number
  children: CompanyNode[]
}

defineProps<{ node: CompanyNode }>()
const { t, te } = useI18n()

// The dot's colour in words; a status this build has no word for is read as the server sent it.
const statusWord = (status: string) => {
  const key = `llcCompanyStatus.${status}`
  return te(key) ? t(key) : status
}

const budgetPercent = (node: CompanyNode) =>
  node.budget_total > 0 ? Math.min(100, Math.round((node.budget_spent / node.budget_total) * 100)) : 0

const budgetBarColor = (node: CompanyNode) => {
  const pct = budgetPercent(node)
  if (pct >= 90) return 'bg-red-500'
  if (pct >= 70) return 'bg-yellow-400'
  return 'bg-green-500'
}
</script>

<template>
  <div
    class="group flex flex-1 min-w-0 items-center gap-3 bg-autobot-bg-elevated rounded-lg border border-autobot-border p-3 hover:border-indigo-300 dark:hover:border-indigo-600 transition-colors"
  >
    <span
      class="w-2.5 h-2.5 rounded-full flex-shrink-0"
      :class="companyStatusColor(node.status)"
      role="img"
      :aria-label="statusWord(node.status)"
    />
    <span class="flex-1 font-semibold text-sm text-autobot-text-primary">{{ node.name }}</span>

    <div class="flex items-center gap-2 w-32">
      <div class="flex-1 bg-autobot-bg-tertiary rounded-full h-1.5">
        <div class="h-1.5 rounded-full" :class="budgetBarColor(node)" :style="{ width: `${budgetPercent(node)}%` }" />
      </div>
      <span class="text-xs text-autobot-text-muted w-8 text-right">{{ budgetPercent(node) }}%</span>
    </div>

    <span v-if="node.agent_count != null" class="text-xs text-autobot-text-muted">{{ t('llc.companyTree.agentCount', { count: node.agent_count }) }}</span>
    <Icon name="chevron-right" size="sm" class="text-autobot-text-muted group-hover:text-indigo-400 transition-colors" />
  </div>
</template>
