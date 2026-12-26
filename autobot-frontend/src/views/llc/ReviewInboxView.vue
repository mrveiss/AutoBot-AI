<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  GH#10533: "My Reviews" — work items an agent (or human) handed to the current
  user for review (status in_review, reviewer_user_id == me). The landing queue
  for the agent→human review loop (FR-HYBRID-05). Clicking opens WorkItemDetail
  where the in_review → Approve/Request-Changes transitions live.
-->
<template>
  <div class="review-inbox">
    <LlcBreadcrumb :items="breadcrumb" />

    <header class="inbox-header">
      <h2 class="inbox-title">{{ $t('nav.llcReviewInbox') }}</h2>
      <span v-if="!loadFailed" class="inbox-count">{{ items.length }}</span>
    </header>

    <div v-if="loading" class="inbox-state">{{ $t('common.loading') }}</div>
    <BaseAlert v-else-if="loadFailed" variant="error" :message="$t('llc.reviewInbox.loadFailed')" data-testid="reviews-load-error">
      <template #actions><BaseButton variant="secondary" size="sm" @click="load">{{ $t('llc.board.retry') }}</BaseButton></template>
    </BaseAlert>
    <ListEmptyState v-else-if="!items.length" icon="check-circle" :title="$t('nav.llcReviewInboxEmpty')" data-testid="reviews-empty" />

    <ul v-else class="review-list">
      <li v-for="item in items" :key="item.id">
        <button type="button" class="review-row" @click="detailItem = item">
          <span class="review-identifier">{{ item.identifier }}</span>
          <span class="review-title">{{ item.title }}</span>
          <span class="review-type">{{ workItemTypeLabel(item.type) }}</span>
        </button>
      </li>
    </ul>

    <WorkItemDetail
      v-if="detailItem"
      :item="detailItem"
      :company-id="companyId"
      @close="detailItem = null"
      @updated="onItemUpdated"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { useUserStore } from '@/stores/useUserStore'
import { createLogger } from '@/utils/debugUtils'
import LlcBreadcrumb, { type BreadcrumbItem } from '@/components/llc/LlcBreadcrumb.vue'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import WorkItemDetail from './WorkItemDetail.vue'
import type { WorkItem } from './workItemTypes'
import { useWorkItemLabels } from '@/composables/useWorkItemLabels'

const route = useRoute()
const api = useApiClient()
const { t } = useI18n()
const { workItemTypeLabel } = useWorkItemLabels()
const userStore = useUserStore()
const logger = createLogger('ReviewInboxView')

const companyId = computed(() => route.params.companyId as string)
const items = ref<WorkItem[]>([])
const loading = ref(false)
// #12707: a failed load must not read as an empty queue.
const loadFailed = ref(false)
const detailItem = ref<WorkItem | null>(null)

const breadcrumb = computed<BreadcrumbItem[]>(() => [
  { label: t('llc.reviewInbox.breadcrumbCompanyOs') },
  { label: t('llc.reviewInbox.breadcrumbMyReviews') },
])

async function load(): Promise<void> {
  const uid = userStore.currentUser?.id
  if (!uid) return
  loading.value = true
  loadFailed.value = false
  try {
    items.value = await api.get<WorkItem[]>(
      `/api/llc/work-items?company_id=${companyId.value}&reviewer=${uid}&status=in_review`,
    )
  } catch (err) {
    logger.error('Failed to load review inbox', err)
    items.value = []
    loadFailed.value = true
  } finally {
    loading.value = false
  }
}

function onItemUpdated(updated: WorkItem): void {
  // A reviewed item leaving in_review drops off the queue.
  if (updated.status !== 'in_review') {
    items.value = items.value.filter((i) => i.id !== updated.id)
    detailItem.value = null
  }
}

onMounted(load)
</script>

<style scoped>
.review-inbox {
  padding: 1.5rem;
}
.inbox-header {
  display: flex;
  align-items: baseline;
  gap: 0.75rem;
  margin-bottom: 1rem;
}
.inbox-title {
  font-size: var(--text-xl);
  font-weight: 600;
  color: var(--text-primary);
  margin: 0;
}
.inbox-count {
  font-size: 0.8125rem;
  color: var(--text-secondary);
}
.inbox-state {
  padding: 2rem 0;
  color: var(--text-secondary);
}
.review-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.review-row {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 0.75rem 1rem;
  text-align: left;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md, 8px);
  background: var(--bg-surface);
  cursor: pointer;
}
.review-row:hover {
  border-color: var(--color-primary);
}
.review-identifier {
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--text-secondary);
}
.review-title {
  flex: 1;
  font-size: 0.9375rem;
  color: var(--text-primary);
}
.review-type {
  font-size: 0.6875rem;
  text-transform: uppercase;
  color: var(--text-secondary);
}
</style>
