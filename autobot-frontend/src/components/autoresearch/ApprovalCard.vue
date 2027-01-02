<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import ApprovalEnvelope from '@/components/approvals/ApprovalEnvelope.vue'
import type { ApprovalMetrics } from '@/composables/useAutoResearch'
import type { RiskTier } from '@/types/riskTier'

const props = defineProps<{
  approval: {
    /** The id of the approval record. */
    id: string
    riskTier?: RiskTier
    metrics?: ApprovalMetrics
  }
  /** A decision on this request is on its way. */
  deciding?: boolean
}>()

const emit = defineEmits<{
  approve: [approvalId: string]
  reject: [approvalId: string]
}>()

const { t } = useI18n()

async function handleApprove() {
  emit('approve', props.approval.id)
}

async function handleReject() {
  emit('reject', props.approval.id)
}
</script>

<template>
  <ApprovalEnvelope
    :title="t('research.approval.title')"
    :risk="approval.riskTier"
    :deciding="deciding"
    @approve="handleApprove"
    @reject="handleReject"
  >
    <div v-if="approval.metrics" class="grid grid-cols-2 gap-2 text-sm">
      <div>
        <span class="text-autobot-text-muted">{{ t('research.approval.baseline') }}</span>
        <span class="ml-1 font-mono">{{ approval.metrics.baseline_val_bpb?.toFixed(4) ?? '---' }}</span>
      </div>
      <div>
        <span class="text-autobot-text-muted">{{ t('research.approval.result') }}</span>
        <span class="ml-1 font-mono">{{ approval.metrics.result_val_bpb?.toFixed(4) ?? '---' }}</span>
      </div>
      <div v-if="approval.metrics.improvement_pct != null" class="col-span-2">
        <span class="text-autobot-text-muted">{{ t('research.approval.improvement') }}</span>
        <span class="ml-1 font-mono text-autobot-success">
          {{ approval.metrics.improvement_pct.toFixed(2) }}%
        </span>
      </div>
    </div>
  </ApprovalEnvelope>
</template>
