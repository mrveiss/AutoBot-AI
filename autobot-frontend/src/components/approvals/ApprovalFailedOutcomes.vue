<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalFailedOutcomes — the signed-in person's own approvals whose action did not complete (#24664).
  Read from the server, so it is there after a reload, and read again when the pending list changes. A row
  opens to say what happened, from the server's stable code.
-->
<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useApiClient } from '@/plugins/api'
import { useApprovalGatesStore } from '@/stores/useApprovalGatesStore'
import { createLogger } from '@/utils/debugUtils'

interface FailedOutcome {
  approval_id: string
  title: string
  decided_at: string | null
  outcome: 'incomplete' | 'failed'
}

const logger = createLogger('ApprovalFailedOutcomes')
const { t, locale } = useI18n()
const store = useApprovalGatesStore()
const outcomes = ref<FailedOutcome[]>([])
const open = ref(new Set<string>())

function toggle(id: string): void {
  if (!open.value.delete(id)) open.value.add(id)
}

async function load(): Promise<void> {
  try {
    const rows = await useApiClient().get<FailedOutcome[]>('/api/approval-gates/failed-outcomes')
    outcomes.value = Array.isArray(rows) ? rows.filter((row) => row.approval_id) : []
  } catch (err) {
    logger.warn('Outcomes of approved requests were not read', err)
  }
}

const decidedAt = (value: string | null): string => (value ? new Date(value).toLocaleString(locale.value) : '')

onMounted(load)
watch(() => store.pending, load)
</script>

<template>
  <section v-if="outcomes.length > 0" class="space-y-1 mb-6" data-testid="failed-outcomes">
    <h3 class="text-lg font-semibold text-autobot-text-primary">{{ t('approvals.outcomes.title') }}</h3>
    <p class="text-sm text-autobot-text-secondary">{{ t('approvals.outcomes.hint') }}</p>
    <ul>
      <li v-for="row in outcomes" :key="row.approval_id" class="flex flex-wrap items-center gap-3 py-1">
        <BaseButton variant="secondary" size="sm" :aria-expanded="open.has(row.approval_id)" @click="toggle(row.approval_id)">
          {{ row.title }}
        </BaseButton>
        <span class="text-sm text-autobot-text-secondary">{{ decidedAt(row.decided_at) }}</span>
        <p v-if="open.has(row.approval_id)" class="w-full text-sm text-autobot-text-primary" data-testid="outcome-reason">
          {{ t(`approvals.outcomes.reasons.${row.outcome}`) }}
        </p>
      </li>
    </ul>
  </section>
</template>
