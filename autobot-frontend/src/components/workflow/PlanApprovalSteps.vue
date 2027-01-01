<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  PlanApprovalSteps: the steps of a plan that waits for approval, inside its ApprovalEnvelope. A warning
  about one step is marked on it and named as its description (#24553); the others stand above the list,
  so all of them come before the approve button.
-->
<template>
  <div v-if="planWide.length" class="mt-4 flex flex-col gap-2" data-testid="plan-order-warnings">
    <OrderWarnings :warnings="planWide" />
  </div>
  <div class="approval-steps">
    <div
      v-for="step in steps"
      :key="step.step_id"
      class="approval-step"
      :class="{ 'high-risk': step.risk_tier === 'high' || step.risk_tier === 'critical' }"
      role="group"
      :aria-labelledby="`${uid}-${step.step_id}`"
      :aria-describedby="ofStep(step.step_id).length ? `${uid}-${step.step_id}-warnings` : undefined"
    >
      <div class="step-header">
        <span :id="`${uid}-${step.step_id}`" class="step-description">{{ step.description }}</span>
        <RiskBadge v-if="step.risk_tier" :tier="step.risk_tier" :label="t(`common.riskTier.${step.risk_tier}`)" />
        <BaseBadge v-else size="sm" :label="step.risk_level" />
      </div>
      <code class="step-command">{{ step.command }}</code>
      <div v-if="ofStep(step.step_id).length" :id="`${uid}-${step.step_id}-warnings`" class="mt-2 flex flex-col gap-2">
        <OrderWarnings :warnings="ofStep(step.step_id)" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, RiskBadge } from '@autobot/ui'
import OrderWarnings from '@/components/workflow/OrderWarnings.vue'
import type { OrderWarning, AutomationWorkflowStep } from '@/types/workflowTemplates'

const props = defineProps<{ steps: AutomationWorkflowStep[]; warnings?: OrderWarning[] }>()
const { t } = useI18n()
const uid = useId()

const ofStep = (stepId: string): OrderWarning[] => (props.warnings ?? []).filter((w) => w.step_id === stepId)
/** Warnings about no listed step, among them one that names a step the plan does not show. */
const planWide = computed(() => (props.warnings ?? []).filter((w) => !props.steps.some((s) => s.step_id === w.step_id)))
</script>

<style scoped>
.approval-steps {
  margin: var(--spacing-4) var(--spacing-0);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}

.approval-step {
  padding: var(--spacing-3);
  background: var(--bg-tertiary);
  border-radius: var(--radius-lg);
  border-left: 3px solid var(--border-default);
}

.approval-step.high-risk {
  border-left-color: var(--color-error);
}

.step-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-2);
}

.step-description {
  font-size: var(--text-sm);
  color: var(--text-primary);
}

.step-command {
  display: block;
  padding: var(--spacing-2);
  background: var(--bg-primary);
  border-radius: var(--radius-default);
  font-size: var(--text-xs);
  color: var(--text-secondary);
  overflow-x: auto;
}
</style>
