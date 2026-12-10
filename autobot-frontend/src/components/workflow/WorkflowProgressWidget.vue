<template>
  <div class="workflow-progress-widget" v-if="activeWorkflow">
    <div class="widget-header" @click="toggleExpanded" tabindex="0" @keyup.enter="$event.target.click()" @keyup.space="$event.target.click()">
      <div class="workflow-info">
        <div class="workflow-title">
          <Icon name="cogs" />
          {{ activeWorkflow.user_message || activeWorkflow.name || activeWorkflow.description }}
        </div>
        <div class="workflow-progress">
          <div class="progress-bar">
            <div
              class="progress-fill"
              :style="{ width: progressPercentage + '%' }"
            ></div>
          </div>
          <span class="progress-text">
            {{ currentStep }}/{{ totalSteps }} - {{ activeWorkflow.status }}
          </span>
        </div>
      </div>

      <div class="widget-controls">
        <BaseButton variant="warning" size="xs" v-if="hasApprovalPending" @click.stop="openApprovals" :aria-label="$t('workflow.progress.warningAriaLabel')">
          <Icon name="exclamation-circle" />
          {{ $t('workflow.progress.approvalRequired') }}
        </BaseButton>
        <button @click.stop="toggleExpanded" class="btn-toggle" :aria-label="$t('workflow.progress.expandAriaLabel')">
          <Icon :name="expanded ? 'chevron-up' : 'chevron-down'" />
        </button>
      </div>
    </div>

    <div v-if="expanded" class="widget-content">
      <div class="workflow-details">
        <div class="detail-row" v-if="activeWorkflow.classification">
          <span class="label">{{ $t('workflow.progress.classification') }}</span>
          <span class="value" :class="activeWorkflow.classification">
            {{ activeWorkflow.classification }}
          </span>
        </div>
        <div class="detail-row" v-if="activeWorkflow.estimated_remaining">
          <span class="label">{{ $t('workflow.progress.estimatedRemaining') }}</span>
          <span class="value">{{ activeWorkflow.estimated_remaining }}</span>
        </div>
        <div class="detail-row" v-if="activeWorkflow.agents_involved?.length">
          <span class="label">{{ $t('workflow.progress.agentsInvolved') }}</span>
          <span class="value">{{ activeWorkflow.agents_involved.join(', ') }}</span>
        </div>
      </div>

      <div class="current-step" v-if="currentStepInfo">
        <h5>{{ $t('workflow.progress.currentStep') }}</h5>
        <div class="step-info">
          <div class="step-title">{{ currentStepInfo.description }}</div>
          <div class="step-meta">
            <span class="agent">{{ currentStepInfo.agent_type || $t('common.unknown') }}</span>
            <span class="status" :class="currentStepInfo.status">
              {{ currentStepInfo.status }}
            </span>
          </div>
        </div>
      </div>

      <div class="widget-actions">
        <BaseButton size="xs" @click="openFullWorkflowView" :aria-label="$t('workflow.progress.viewAriaLabel')">
          <Icon name="external-link-alt" />
          {{ $t('workflow.progress.viewFullWorkflow') }}
        </BaseButton>
        <BaseButton variant="error" size="xs" @click="cancelWorkflow" :aria-label="$t('workflow.progress.cancelAriaLabel')">
          <Icon name="stop" />
          {{ $t('workflow.progress.cancel') }}
        </BaseButton>
      </div>
    </div>
  </div>
</template>

<script setup>
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { createLogger } from '@/utils/debugUtils'
import { getWorkflowStepDisplay } from '@/utils/workflowStepProgress'
import apiClient from '@/utils/ApiClient'
import { usePollingJob } from '@/composables/usePollingJob'

const { t } = useI18n()
const { confirm } = useConfirmDialog()

const logger = createLogger('WorkflowProgressWidget')

// Props
const props = defineProps({
  workflowId: String
})

// Emits
const emit = defineEmits(['open-full-view', 'workflow-cancelled'])

// Reactive state
const activeWorkflow = ref(null)
const workflowSteps = ref([])
const expanded = ref(false)
const { start: _startRefresh, stop: _stopRefresh } = usePollingJob(
  async () => { await loadWorkflowData(); return null },
  { intervalMs: 3000, maxAttempts: Number.MAX_SAFE_INTEGER }
)

// Computed properties
// workflow-automation reports `current_step` 1-based and bounded by total_steps.
const display = computed(() => (activeWorkflow.value ? getWorkflowStepDisplay(activeWorkflow.value, { indexBase: 1 }) : null))

const progressPercentage = computed(() => {
  if (!activeWorkflow.value) return 0
  return display.value.percent
})

const currentStep = computed(() => {
  return display.value ? display.value.current : 0
})

const totalSteps = computed(() => {
  return activeWorkflow.value ? activeWorkflow.value.total_steps : 0
})

const currentStepInfo = computed(() => {
  if (!activeWorkflow.value) return null
  const info = activeWorkflow.value.current_step_info
  if (info) return info
  const step = workflowSteps.value[activeWorkflow.value.current_step - 1]
  return step ?? null
})

const hasApprovalPending = computed(() => {
  return currentStepInfo.value && currentStepInfo.value.status === 'waiting_approval'
})

// Methods
const loadWorkflowData = async () => {
  if (!props.workflowId) return

  try {
    const path = { workflow_id: props.workflowId }
    // The refs below are untyped, so the detail body is read as an open dictionary.
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    type Detail = { workflow: Record<string, any> }
    const [detail, progress] = (await Promise.all([
      apiClient.call('get', '/api/workflow-automation/workflow_status/{workflow_id}', { path }),
      apiClient.call('get', '/api/workflow-automation/workflow_progress/{workflow_id}', { path })
    ])) as [Detail, Record<string, unknown>]
    // Detail carries the steps and lifecycle stamps; progress carries the
    // bounded 1-based step, the derived status and the current step's info.
    activeWorkflow.value = { ...detail.workflow, ...progress }
    workflowSteps.value = detail.workflow.steps || []
  } catch (error) {
    logger.error('Failed to load workflow data:', error)
  }
}

const toggleExpanded = () => {
  expanded.value = !expanded.value
}

const openApprovals = () => {
  // Navigate to approvals or emit event
  emit('open-full-view', 'approvals')
}

const openFullWorkflowView = () => {
  emit('open-full-view', 'workflow')
}

const cancelWorkflow = async () => {
  if (!(await confirm({ title: t('common.confirm'), message: t('workflow.progress.cancelConfirm') }))) return

  try {
    await apiClient.call('post', '/api/workflow-automation/control_workflow', {
      body: { workflow_id: props.workflowId, action: 'cancel' }
    })
    activeWorkflow.value = null
    emit('workflow-cancelled', props.workflowId)
  } catch (error) {
    logger.error('Failed to cancel workflow:', error)
  }
}

// Lifecycle
onMounted(() => {
  loadWorkflowData()
  _startRefresh('')
})

onUnmounted(() => {
  _stopRefresh()
})
</script>

<style scoped>
.workflow-progress-widget {
  position: fixed;
  bottom: var(--spacing-5);
  right: var(--spacing-5);
  width: 400px;
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  z-index: var(--z-toast);
  border: 1px solid var(--border-default);
}

.widget-header {
  display: flex;
  align-items: center;
  padding: var(--spacing-4);
  cursor: pointer;
  border-bottom: 1px solid var(--border-subtle);
}

.widget-header:hover {
  background: var(--bg-hover);
}

.workflow-info {
  flex: 1;
  min-width: 0;
}

.workflow-title {
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin-bottom: var(--spacing-2);
  display: flex;
  align-items: center;
  gap: var(--spacing-1-5);
  font-size: var(--text-sm);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.workflow-progress {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.progress-bar {
  flex: 1;
  height: 6px;
  background: var(--bg-tertiary);
  border-radius: var(--radius-md);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: var(--color-primary);
  transition: width var(--duration-300) var(--ease-out);
}

.progress-text {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  white-space: nowrap;
}

.widget-controls {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  margin-left: var(--spacing-3);
}

.btn-toggle {
  background: none;
  border: none;
  color: var(--text-tertiary);
  cursor: pointer;
  padding: var(--spacing-1-5);
  border-radius: var(--radius-default);
}

.btn-toggle:hover {
  background: var(--bg-hover);
  color: var(--text-secondary);
}

.widget-content {
  padding: var(--spacing-4);
}

.workflow-details {
  margin-bottom: var(--spacing-4);
}

.detail-row {
  display: flex;
  justify-content: space-between;
  margin-bottom: var(--spacing-2);
  font-size: var(--text-sm);
}

.label {
  font-weight: var(--font-semibold);
  color: var(--text-secondary);
}

.value {
  color: var(--text-tertiary);
}

.value.simple { color: var(--color-success); }
.value.research { color: var(--color-info); }
.value.install { color: var(--color-warning); }
.value.complex { color: var(--color-error); }

.current-step {
  margin-bottom: var(--spacing-4);
  padding: var(--spacing-3);
  background: var(--bg-secondary);
  border-radius: var(--radius-md);
}

.current-step h5 {
  margin: 0 0 var(--spacing-2) 0;
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.step-info .step-title {
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin-bottom: var(--spacing-1);
}

.step-meta {
  display: flex;
  gap: var(--spacing-3);
  font-size: var(--text-xs);
}

.agent {
  background: var(--bg-tertiary);
  padding: var(--spacing-0-5) var(--spacing-1-5);
  border-radius: var(--radius-sm);
  font-weight: var(--font-semibold);
}

.status {
  text-transform: uppercase;
  font-weight: var(--font-semibold);
}

.widget-actions {
  display: flex;
  gap: var(--spacing-2);
}

.widget-actions :deep(.aui-btn) {
  flex: 1;
}

</style>
