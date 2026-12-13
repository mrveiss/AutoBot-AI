<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  WorkflowPlanDetail (#19938): one plan, steps 1 to 4 of the flow. The status is the server's;
  this view never computes one. Steps 1-4 edit the plan; step 5 previews, approves and converts it.
  An approved or converted plan is read-only in steps 1-4.
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseSkeleton, BaseSpinner, useToast } from '@autobot/ui'
import PlannerMapStep from './PlannerMapStep.vue'
import PlannerMeasureStep from './PlannerMeasureStep.vue'
import PlannerOneNumberStep from './PlannerOneNumberStep.vue'
import PlannerLabelBoard from './PlannerLabelBoard.vue'
import PlannerConvertStep from './PlannerConvertStep.vue'
import { describeApiError } from '@/composables/llc/apiErrorMessage'
import { blockerText } from '@/composables/llc/workflowPlanGate'
import { isActiveStatus, STATUS_ORDER, type GateResponse, type Plan } from '@/composables/llc/workflowPlanTypes'
import type { WorkflowPlansApi } from '@/composables/llc/useWorkflowPlans'

const STEPS = ['map', 'measure', 'oneNumber', 'label', 'convert'] as const
type StepId = (typeof STEPS)[number]

const props = defineProps<{ planKey: string; api: WorkflowPlansApi }>()
const emit = defineEmits<{ back: [] }>()
const { t, te } = useI18n()
const { showToast } = useToast()

const plan = ref<Plan | null>(null)
const gate = ref<GateResponse | null>(null)
const warnings = ref<string[]>([])
const loadError = ref('')
/** Set when a re-read failed: what is on screen may not be what the server holds. */
const staleError = ref('')
/** Which of the two reads failed: the plan, the gate, or both. */
const staleKind = ref<'plan' | 'gate' | 'both'>('plan')
const busy = ref(false)
const step = ref<StepId>('map')
const editable = computed(() => !!plan.value && isActiveStatus(plan.value.status))

async function refreshGate() {
  gate.value = await props.api.gate(props.planKey)
}

async function load() {
  loadError.value = ''
  try {
    plan.value = await props.api.get(props.planKey)
    await refreshGate()
  } catch (err: unknown) {
    loadError.value = describeApiError(err, t('llc.workflowPlanner.loadFailed'))
  }
}

/** One write at a time: the server returns the whole plan, which replaces the local copy. */
async function run(call: () => Promise<Plan>) {
  if (busy.value) return
  busy.value = true
  try {
    plan.value = await call()
    await reread(false)
  } catch (err: unknown) {
    showToast(describeApiError(err, t('llc.workflowPlanner.saveFailed')), 'error')
  } finally {
    busy.value = false
  }
}

/** A convert-step action finished: take the plan it returned, or re-read both when it was refused. */
async function onConverted(next?: Plan) {
  if (next) plan.value = next
  await reread(!next)
}

/** Re-read gate (and plan when asked), each on its own so one failure never hides the other's result. */
async function reread(withPlan: boolean) {
  const reads = await Promise.allSettled([
    withPlan ? props.api.get(props.planKey) : Promise.resolve(plan.value),
    props.api.gate(props.planKey),
  ])
  const [planRead, gateRead] = reads
  if (planRead.status === 'fulfilled' && planRead.value) plan.value = planRead.value
  if (gateRead.status === 'fulfilled') gate.value = gateRead.value
  markStale(planRead, gateRead)
}

/** A failed re-read marks the screen stale with a retry, naming what failed, never a silent toast. */
function markStale(planRead: PromiseSettledResult<unknown>, gateRead: PromiseSettledResult<unknown>) {
  const failed = [planRead, gateRead].find((r): r is PromiseRejectedResult => r.status === 'rejected')
  if (!failed) {
    staleError.value = ''
    return
  }
  const both = planRead.status === 'rejected' && gateRead.status === 'rejected'
  staleKind.value = both ? 'both' : planRead.status === 'rejected' ? 'plan' : 'gate'
  staleError.value = describeApiError(failed.reason, t('llc.workflowPlanner.loadFailed'))
}

const retryReread = () => reread(true)

const saveMap = (body: Parameters<WorkflowPlansApi['putMap']>[1]) =>
  run(async () => {
    const res = await props.api.putMap(props.planKey, body)
    warnings.value = res.validation.warnings
    return res.plan
  })

onMounted(load)
</script>

<template>
  <div data-testid="plan-detail">
    <div class="mb-3 flex items-center gap-3">
      <BaseButton size="sm" variant="ghost" data-testid="plan-back" @click="emit('back')">{{ t('llc.workflowPlanner.back') }}</BaseButton>
      <h3 v-if="plan" class="text-lg font-semibold text-autobot-text-primary">{{ plan.name }}</h3>
    </div>

    <BaseAlert v-if="loadError" variant="error" :message="loadError" data-testid="plan-load-error" />
    <div v-else-if="!plan" class="py-6" data-testid="plan-loading">
      <BaseSpinner :label="t('llc.workflowPlanner.loading')" />
      <BaseSkeleton :lines="3" />
    </div>

    <template v-else>
      <BaseAlert v-if="staleError" variant="warning" class="mb-3" :message="t(`llc.workflowPlanner.stale.${staleKind}`, { reason: staleError })" data-testid="plan-stale">
        <template #actions>
          <BaseButton size="sm" variant="outline" data-testid="plan-reread" @click="retryReread">{{ t('llc.workflowPlanner.rereadRetry') }}</BaseButton>
        </template>
      </BaseAlert>

      <ol class="mb-3 flex flex-wrap gap-2" :aria-label="t('llc.workflowPlanner.statusFlow')">
        <li v-for="s in STATUS_ORDER" :key="s">
          <BaseBadge :variant="s === plan.status ? 'primary' : 'neutral'" :tone="s === plan.status ? 'solid' : 'subtle'" size="sm" :label="t(`llc.workflowPlanner.status.${s}`)" :data-testid="`status-${s}`" />
        </li>
      </ol>

      <BaseAlert v-if="!editable" variant="info" :message="t('llc.workflowPlanner.readOnly', { status: t(`llc.workflowPlanner.status.${plan.status}`) })" data-testid="status-read-only" />

      <div class="mb-3 flex flex-wrap gap-2" role="tablist">
        <BaseButton v-for="(s, i) in STEPS" :key="s" size="sm" :variant="step === s ? 'primary' : 'outline'" role="tab" :aria-selected="step === s" :data-testid="`step-${s}`" @click="step = s">
          {{ i + 1 }} {{ t(`llc.workflowPlanner.steps.${s}`) }}
        </BaseButton>
      </div>

      <PlannerConvertStep v-if="step === 'convert'" :plan="plan" :gate="gate" :api="api" :stale="!!staleError" @changed="onConverted" />

      <fieldset v-else :disabled="!editable" class="border-0 p-0">
        <PlannerMapStep
          v-if="step === 'map'"
          :plan="plan"
          :busy="busy"
          :warnings="warnings"
          @map="saveMap"
          @add-lane="(b) => run(() => api.addLane(planKey, b))"
          @patch-lane="(k, b) => run(() => api.patchLane(planKey, k, b))"
          @delete-lane="(k) => run(() => api.deleteLane(planKey, k))"
          @add-step="(b) => run(() => api.addStep(planKey, b))"
          @patch-step="(k, b) => run(() => api.patchStep(planKey, k, b))"
          @delete-step="(k) => run(() => api.deleteStep(planKey, k))"
          @add-edge="(b) => run(() => api.addEdge(planKey, b))"
          @patch-edge="(f, to, b) => run(() => api.patchEdge(planKey, f, to, b))"
          @delete-edge="(f, to) => run(() => api.deleteEdge(planKey, f, to))"
          @wait-note="(k, n) => run(() => api.setWaitNote(planKey, k, n))" />
        <PlannerMeasureStep v-else-if="step === 'measure'" :plan="plan" :busy="busy" @save="(k, b) => run(() => api.putMetric(planKey, k, b))" @clear="(k) => run(() => api.deleteMetric(planKey, k))" />
        <PlannerOneNumberStep v-else-if="step === 'oneNumber'" :plan="plan" :busy="busy" :rank="(k) => api.oneNumberCandidates(planKey, k)" @save="(b) => run(() => api.putOneNumber(planKey, b))" />
        <PlannerLabelBoard v-else :plan="plan" :busy="busy" @breakdown="(k, b) => run(() => api.putBreakdown(planKey, k, b))" @add-edge-case="(k, b) => run(() => api.addEdgeCase(planKey, k, b))" @patch-edge-case="(k, b) => run(() => api.patchEdgeCase(planKey, k, b))" @delete-edge-case="(k) => run(() => api.deleteEdgeCase(planKey, k))" @classify="(k, l) => run(() => api.classifySubStep(planKey, k, l))" @acknowledge="run(() => api.acknowledgeByHand(planKey))" />
      </fieldset>

      <div v-if="gate?.missing.length && step !== 'convert'" class="mt-4" data-testid="gate-missing">
        <h4 class="text-sm font-semibold text-autobot-text-primary">{{ t('llc.workflowPlanner.gate.missing') }}</h4>
        <ul class="text-sm text-autobot-text-secondary">
          <li v-for="m in gate.missing" :key="`${m.gate}-${m.step ?? ''}-${m.message}`">{{ blockerText(m, { t, te }) }}</li>
        </ul>
      </div>
    </template>
  </div>
</template>
