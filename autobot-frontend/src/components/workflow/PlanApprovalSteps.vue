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
  <div class="my-4 flex flex-col gap-2">
    <div
      v-for="step in steps"
      :key="step.step_id"
      class="rounded-lg border-s-[3px] bg-autobot-bg-tertiary p-3"
      :class="isHighRisk(step) ? 'border-s-autobot-error' : 'border-s-autobot-border'"
      role="group"
      :aria-labelledby="`${uid}-${step.step_id}`"
      :aria-describedby="ofStep(step.step_id).length ? `${uid}-${step.step_id}-warnings` : undefined"
    >
      <div class="mb-2 flex items-center justify-between">
        <span :id="`${uid}-${step.step_id}`" class="text-sm text-autobot-text-primary">{{ step.description }}</span>
        <RiskBadge v-if="step.risk_tier" :tier="step.risk_tier" :label="t(`common.riskTier.${step.risk_tier}`)" />
        <BaseBadge v-else size="sm" :label="step.risk_level" />
      </div>
      <code
        class="block overflow-x-auto rounded bg-autobot-bg-primary p-2 font-mono text-xs text-autobot-text-secondary"
      >{{ step.command }}</code>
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

const isHighRisk = (step: AutomationWorkflowStep): boolean => step.risk_tier === 'high' || step.risk_tier === 'critical'

const ofStep = (stepId: string): OrderWarning[] => (props.warnings ?? []).filter((w) => w.step_id === stepId)
/** Warnings about no listed step, among them one that names a step the plan does not show. */
const planWide = computed(() => (props.warnings ?? []).filter((w) => !props.steps.some((s) => s.step_id === w.step_id)))
</script>
