<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  StepApprovalList: the StepApprovalCards in a bounded vertical scroll region (#21033), so
  tall prompts never push the approve / skip buttons out of reach. Rendered outside the
  loading / error / content switch, so the bound applies in every state.
  It also says when notices are not arriving (#24512), since a waiting step may then be missing.
-->
<template>
  <BaseAlert v-if="noticesDown" variant="warning" :message="$t('workflow.builder.noticesNotArriving')" />
  <div v-if="steps.length" class="max-h-96 overflow-y-auto" data-testid="step-approval-list">
    <StepApprovalCard
      v-for="s in steps"
      :key="s.step_id"
      :step="s"
      :workflow-id="workflowId"
      :approve="approve"
      :skip="skip"
    />
  </div>
</template>

<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
import StepApprovalCard from '@/components/workflow/StepApprovalCard.vue'

type Props = InstanceType<typeof StepApprovalCard>['$props']

defineProps<{
  steps: Array<Props['step']>
  workflowId: string
  approve: Props['approve']
  skip: Props['skip']
  noticesDown?: boolean
}>()
</script>
