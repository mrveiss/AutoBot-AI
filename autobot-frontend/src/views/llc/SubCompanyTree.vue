<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

import { ref, onMounted } from 'vue'
import { BaseAlert } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { useRouter } from 'vue-router'
import { markExpanded, mapTree } from '@/composables/llc/useLlcTree'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import CompanyTreeNode from './CompanyTreeNode.vue'
import type { CompanyNode } from './CompanyTreeNode.vue'

const logger = createLogger('SubCompanyTree')
const api = useApiClient()
const router = useRouter()
const { t } = useI18n()

const tree = ref<CompanyNode[]>([])
const isLoading = ref(false)
const error = ref<string | null>(null)

// Raw recursive shape returned by GET /api/llc/companies/{id}/tree.
interface RawCompanyTreeNode {
  id: string
  name: string
  slug?: string
  llc_status?: string
  children?: RawCompanyTreeNode[]
}

function statusOf(llcStatus?: string): CompanyNode['status'] {
  if (llcStatus === 'active') return 'active'
  if (llcStatus === 'paused') return 'paused'
  return 'inactive'
}

function toCompanyNode(raw: RawCompanyTreeNode, children: CompanyNode[]): CompanyNode {
  return {
    id: raw.id,
    name: raw.name,
    status: statusOf(raw.llc_status),
    // Budget is not exposed by the tree endpoint; shown as 0 until a
    // budget-aware tree endpoint exists (#9861).
    budget_spent: 0,
    budget_total: 0,
    children,
    expanded: false,
  }
}

async function fetchTree() {
  isLoading.value = true
  error.value = null
  try {
    // No global tree route exists — build the forest from the root-company
    // list plus each root's recursive subtree (#9861).
    const roots = await api.get<{ id: string }[]>('/api/llc/companies/')
    const subtrees = await Promise.all(
      (roots ?? []).map((c) => api.get<RawCompanyTreeNode>(`/api/llc/companies/${c.id}/tree`)),
    )
    tree.value = subtrees.filter(Boolean).map((subtree) => mapTree(subtree, toCompanyNode))
    markExpanded(tree.value, true)
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : String(err)
    logger.error('Failed to fetch company tree:', msg)
    error.value = msg
  } finally {
    isLoading.value = false
  }
}

function toggle(node: CompanyNode) {
  node.expanded = !node.expanded
}

function navigate(node: CompanyNode) {
  router.push({ path: '/llc/dashboard', query: { company: node.id } })
}

onMounted(fetchTree)
</script>

<template>
  <div class="p-4 max-w-5xl mx-auto">
    <h1 class="text-2xl font-bold text-autobot-text-primary mb-6">{{ t('llc.companyTree.title') }}</h1>

    <BaseAlert v-if="error" variant="error" class="mb-4" :message="error">
      <template #actions>
        <button class="underline" @click="fetchTree">{{ t('llc.companyTree.retry') }}</button>
      </template>
    </BaseAlert>

    <div v-if="isLoading" class="text-center py-12 text-autobot-text-muted">{{ t('llc.companyTree.loading') }}</div>

    <ListEmptyState v-else-if="tree.length === 0 && !error" icon="sitemap" :title="t('llc.companyTree.empty')" data-testid="company-tree-empty" />

    <div v-else class="space-y-2">
      <CompanyTreeNode
        v-for="company in tree"
        :key="company.id"
        :node="company"
        :depth="0"
        @toggle="toggle"
        @navigate="navigate"
      />
    </div>
  </div>
</template>
