<script setup lang="ts">
import { BaseAlert, BaseModal, usePollingJob, createLogger } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * Infrastructure Wizard Component
 *
 * Issue #786: Multi-step wizard for running infrastructure setup playbooks
 * such as database deployment, monitoring setup, etc.
 */

import { ref, computed, watch, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { slmApiClient } from '@/utils/ApiClient'
import { PLAYBOOK_EXECUTE_TIMEOUT_MS, POLLED_READ_MAX_RETRIES } from '@/constants/api-timeouts'
import type { PlaybookInfo, PlaybookExecution } from '@/types/slm'

const logger = createLogger('InfrastructureWizard')


const props = defineProps<{
  visible: boolean
}>()

const emit = defineEmits<{
  close: []
  executed: [executionId: string]
}>()

const step = ref(1)
const playbooks = ref<PlaybookInfo[]>([])
const selectedPlaybookId = ref<string>('')
const isLoadingPlaybooks = ref(false)
const isExecuting = ref(false)
const executeError = ref<string | null>(null)
const currentExecution = ref<PlaybookExecution | null>(null)
const customVariables = ref<Record<string, string>>({})
const confirmationChecked = ref(false)

const { t } = useI18n()

/** Execution status is polled every second while a playbook runs. */
const STATUS_POLL_INTERVAL_MS = 1000

const selectedPlaybook = computed(() =>
  playbooks.value.find((p) => p.id === selectedPlaybookId.value)
)

const canProceedStep1 = computed(() => selectedPlaybookId.value !== '')

const canProceedStep2 = computed(() => {
  if (!selectedPlaybook.value) return false
  if (selectedPlaybook.value.requires_confirmation && !confirmationChecked.value) {
    return false
  }
  return true
})

const playbooksByCategory = computed(() => {
  const groups: Record<string, PlaybookInfo[]> = Object.create(null)
  for (const playbook of playbooks.value) {
    if (!groups[playbook.category]) {
      groups[playbook.category] = []
    }
    groups[playbook.category].push(playbook)
  }
  return groups
})

const isExecutionComplete = computed(() =>
  currentExecution.value?.status === 'completed' ||
  currentExecution.value?.status === 'failed' ||
  currentExecution.value?.status === 'cancelled'
)

watch(
  () => props.visible,
  (visible) => {
    if (visible) {
      reset()
      loadPlaybooks()
    } else {
      stopPolling()
    }
  }
)

onMounted(() => {
  if (props.visible) {
    loadPlaybooks()
  }
})

function reset(): void {
  step.value = 1
  selectedPlaybookId.value = ''
  executeError.value = null
  currentExecution.value = null
  customVariables.value = {}
  confirmationChecked.value = false
  stopPolling()
}

function stopPolling(): void {
  statusPoller.stop()
}

async function loadPlaybooks(): Promise<void> {
  isLoadingPlaybooks.value = true
  try {
    // All four calls here built `Bearer ${sessionStorage.getItem(...)}`
    // UNCONDITIONALLY, sending the literal `Bearer null` with no session. The
    // client reads the same key (with a localStorage fallback) and omits the
    // header when there is no token, and supplies the base URL, a timeout and
    // the 401 handling these calls had none of (#13140).
    const data = await slmApiClient.get<{ playbooks: PlaybookInfo[] }>(
      '/infrastructure/playbooks'
    )
    playbooks.value = data.playbooks
  } catch (e) {
    // A non-OK response used to be logged in an else branch and a thrown one
    // here; `get()` rejects on both, so there is now one failure path.
    logger.error('Error loading playbooks:', e)
  } finally {
    isLoadingPlaybooks.value = false
  }
}

async function execute(): Promise<void> {
  if (!selectedPlaybook.value) return

  isExecuting.value = true
  executeError.value = null

  try {
    // `rawRequest` keeps the `error.detail` body surfaced in `executeError`.
    // Registering a run resolves the inventory, so it gets the longer playbook
    // budget rather than the client's 30s default.
    const response = await slmApiClient.rawRequest('/infrastructure/execute', {
      method: 'POST',
      timeout: PLAYBOOK_EXECUTE_TIMEOUT_MS,
      body: {
        playbook_id: selectedPlaybookId.value,
        variables: customVariables.value,
      },
    })

    if (!response.ok) {
      const error = await response.json()
      throw new Error(error.detail || t('infrastructureWizard.failedToExecutePlaybook'))
    }

    const data = await response.json()
    currentExecution.value = data.execution
    step.value = 3

    // Start polling for status
    startStatusPolling(data.execution.execution_id)
  } catch (e) {
    executeError.value = e instanceof Error ? e.message : t('infrastructureWizard.failedToExecutePlaybook')
  } finally {
    isExecuting.value = false
  }
}

async function fetchExecutionStatus(executionId: string): Promise<PlaybookExecution> {
  // `POLLED_READ_MAX_RETRIES`: this runs on a 1s interval, and the client's
  // default GET retry (3 attempts, ~3s of exponential backoff) would leave
  // several ticks in flight at once and make the reported status lag the run
  // it describes. A failed tick is retried by the next tick, not in-place.
  const data = await slmApiClient.get<{ execution: PlaybookExecution }>(
    `/infrastructure/executions/${executionId}`,
    { maxRetries: POLLED_READ_MAX_RETRIES }
  )
  currentExecution.value = data.execution
  return data.execution
}

// usePollingJob stops on unmount too, which the hand-rolled interval did not (#19482).
// No consecutiveErrorLimit: a running playbook keeps being watched through transient
// failures, as before, rather than freezing its status.
const statusPoller = usePollingJob(fetchExecutionStatus, {
  intervalMs: STATUS_POLL_INTERVAL_MS,
  maxAttempts: Infinity,
  isComplete: () => isExecutionComplete.value,
  onDone: (execution) => emit('executed', execution.execution_id),
})

function startStatusPolling(executionId: string): void {
  statusPoller.start(executionId)
}

async function cancelExecution(): Promise<void> {
  if (!currentExecution.value) return

  try {
    const data = await slmApiClient.post<{ execution: PlaybookExecution }>(
      `/infrastructure/executions/${currentExecution.value.execution_id}/cancel`
    )
    currentExecution.value = data.execution
    stopPolling()
  } catch (e) {
    logger.error('Error cancelling execution:', e)
  }
}

function nextStep(): void {
  if (step.value < 3) {
    step.value++
  }
}

function prevStep(): void {
  if (step.value > 1) {
    step.value--
  }
}

function getCategoryIcon(category: string): string {
  switch (category) {
    case 'database':
      return 'M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4m0 5c0 2.21-3.582 4-8 4s-8-1.79-8-4'
    case 'monitoring':
      return 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z'
    case 'security':
      return 'M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z'
    case 'networking':
      return 'M21 12a9 9 0 01-9 9m9-9a9 9 0 00-9-9m9 9H3m9 9a9 9 0 01-9-9m9 9c1.657 0 3-4.03 3-9s-1.343-9-3-9m0 18c-1.657 0-3-4.03-3-9s1.343-9 3-9m-9 9a9 9 0 019-9'
    case 'storage':
      return 'M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4'
    default:
      return 'M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z'
  }
}

function getStatusColor(status: string): string {
  switch (status) {
    case 'completed':
      return 'text-autobot-success bg-autobot-pill-ok-bg'
    case 'failed':
      return 'text-autobot-pill-bad-fg bg-autobot-pill-bad-bg'
    case 'running':
      return 'text-autobot-text-link bg-autobot-pill-info-bg'
    case 'cancelled':
      return 'text-autobot-text-secondary bg-autobot-bg-tertiary'
    default:
      return 'text-autobot-warning bg-autobot-pill-warn-bg'
  }
}
</script>

<template>
  <!-- Locked while a playbook runs: leaving would orphan the execution (#14777). -->
  <BaseModal
    v-if="visible"
    :model-value="true"
    :title="$t('infrastructureWizard.infrastructureSetupWizard')"
    width="48rem"
    :locked="currentExecution?.status === 'running'"
    :close-label="$t('infrastructureWizard.close')"
    @close="$emit('close')"
  >
    <template #subtitle>{{ $t('infrastructureWizard.stepValue0Of3', { value0: step }) }}</template>

    <!-- Progress Bar -->
    <div>
      <div class="flex items-center gap-2">
        <div
          v-for="s in 3"
          :key="s"
          :class="[
            'flex-1 h-2 rounded-full transition-colors',
            s <= step ? 'bg-autobot-primary' : 'bg-autobot-bg-active',
          ]"
        />
      </div>
      <div class="flex justify-between mt-2 text-xs text-autobot-text-tertiary">
        <span>{{ $t('infrastructureWizard.selectPlaybook') }}</span>
        <span>{{ $t('infrastructureWizard.reviewConfigure') }}</span>
        <span>{{ $t('infrastructureWizard.execute') }}</span>
      </div>
    </div>

    <!-- Content -->
    <div class="pt-4">
      <!-- Step 1: Select Playbook -->
      <div v-if="step === 1">
        <h4 class="text-base font-medium text-autobot-text-primary mb-4">{{ $t('infrastructureWizard.selectInfrastructurePlaybook') }}</h4>

        <div v-if="isLoadingPlaybooks" class="flex items-center justify-center py-8">
          <div class="animate-spin w-6 h-6 border-2 border-autobot-primary border-t-transparent rounded-full" />
        </div>

        <div v-else class="space-y-6">
          <div v-for="(categoryPlaybooks, category) in playbooksByCategory" :key="category">
            <div class="flex items-center gap-2 mb-3">
              <svg class="w-5 h-5 text-autobot-text-tertiary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="getCategoryIcon(category)" />
              </svg>
              <h5 class="text-sm font-medium text-autobot-text-secondary uppercase tracking-wide">{{ category }}</h5>
            </div>
            <div class="space-y-2">
              <div
                v-for="playbook in categoryPlaybooks"
                :key="playbook.id"
                @click="selectedPlaybookId = playbook.id"
                :class="[
                  'p-4 border rounded-lg cursor-pointer transition-all',
                  selectedPlaybookId === playbook.id
                    ? 'border-autobot-primary bg-autobot-primary-bg ring-2 ring-autobot-primary-light'
                    : 'border-autobot-border hover:border-autobot-border-strong',
                ]"
              >
                <div class="flex items-start gap-3">
                  <div
                    :class="[
                      'w-5 h-5 mt-0.5 rounded-full border-2 flex items-center justify-center transition-colors',
                      selectedPlaybookId === playbook.id
                        ? 'border-autobot-primary bg-autobot-primary'
                        : 'border-autobot-border-strong',
                    ]"
                  >
                    <div
                      v-if="selectedPlaybookId === playbook.id"
                      class="w-2 h-2 bg-autobot-bg-secondary rounded-full"
                    />
                  </div>
                  <div class="flex-1">
                    <div class="font-medium text-autobot-text-primary">{{ playbook.name }}</div>
                    <div class="text-sm text-autobot-text-tertiary mt-1">{{ playbook.description }}</div>
                    <div class="flex flex-wrap gap-2 mt-2">
                      <span
                        v-for="host in playbook.target_hosts"
                        :key="host"
                        class="px-2 py-0.5 text-xs bg-autobot-bg-tertiary text-autobot-text-secondary rounded-sm"
                      >
                        {{ host }}
                      </span>
                      <span class="px-2 py-0.5 text-xs bg-autobot-pill-info-bg text-autobot-text-link rounded-sm">
                        ~{{ playbook.estimated_duration }}
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Step 2: Review & Configure -->
      <div v-else-if="step === 2 && selectedPlaybook">
        <h4 class="text-base font-medium text-autobot-text-primary mb-4">{{ $t('infrastructureWizard.reviewConfiguration') }}</h4>

        <!-- Error Message -->
        <BaseAlert v-if="executeError" variant="error" class="mb-4" :message="executeError" />

        <div class="space-y-4">
          <!-- Playbook Summary -->
          <div class="p-4 bg-autobot-bg-secondary rounded-lg">
            <div class="text-sm text-autobot-text-tertiary mb-1">{{ $t('infrastructureWizard.selectedPlaybook') }}</div>
            <div class="font-medium text-autobot-text-primary">{{ selectedPlaybook.name }}</div>
            <div class="text-sm text-autobot-text-secondary mt-1">{{ selectedPlaybook.description }}</div>
          </div>

          <!-- Target Hosts -->
          <div class="p-4 bg-autobot-bg-secondary rounded-lg">
            <div class="text-sm text-autobot-text-tertiary mb-2">{{ $t('infrastructureWizard.targetHosts') }}</div>
            <div class="flex flex-wrap gap-2">
              <span
                v-for="host in selectedPlaybook.target_hosts"
                :key="host"
                class="px-3 py-1 bg-autobot-primary-bg text-autobot-primary-hover rounded-full text-sm font-medium"
              >
                {{ host }}
              </span>
            </div>
          </div>

          <!-- Default Variables -->
          <div class="p-4 bg-autobot-bg-secondary rounded-lg">
            <div class="text-sm text-autobot-text-tertiary mb-2">{{ $t('infrastructureWizard.defaultVariables') }}</div>
            <div class="font-mono text-sm">
              <div
                v-for="(value, key) in selectedPlaybook.variables"
                :key="key"
                class="flex justify-between py-1 border-b border-autobot-border last:border-0"
              >
                <span class="text-autobot-text-secondary">{{ key }}:</span>
                <span class="text-autobot-text-primary">{{ value }}</span>
              </div>
            </div>
          </div>

          <!-- Warning/Confirmation -->
          <BaseAlert
            v-if="selectedPlaybook.requires_confirmation"
            variant="warning"
            :title="$t('infrastructureWizard.confirmationRequired')"
          >
            <p>
              {{ $t('infrastructureWizard.thisPlaybookWillMake') }}
            </p>
            <label class="flex items-center gap-2 mt-3">
              <input
                v-model="confirmationChecked"
                type="checkbox"
                class="rounded-sm"
              />
              <span>
                {{ $t('infrastructureWizard.iUnderstandTheChanges') }}
              </span>
            </label>
          </BaseAlert>

          <!-- What happens next -->
          <BaseAlert variant="info" :title="$t('infrastructureWizard.whatHappensNext')">
            <ul class="space-y-1">
              <li>{{ $t('infrastructureWizard.1AnsiblePlaybookWill') }}</li>
              <li>{{ $t('infrastructureWizard.2SSHConnectionsTo') }}</li>
              <li>{{ $t('infrastructureWizard.3InfrastructureComponentsInstalled') }}</li>
              <li>{{ $t('infrastructureWizard.4ServicesWillBe') }}</li>
            </ul>
            <p class="mt-2">{{ $t('infrastructureWizard.estimatedTimeValue0', { value0: selectedPlaybook.estimated_duration }) }}</p>
          </BaseAlert>
        </div>
      </div>

      <!-- Step 3: Execution -->
      <div v-else-if="step === 3 && currentExecution">
        <div class="flex items-center justify-between mb-4">
          <h4 class="text-base font-medium text-autobot-text-primary">{{ $t('infrastructureWizard.executionProgress') }}</h4>
          <span
            :class="[
              'px-3 py-1 rounded-full text-sm font-medium',
              getStatusColor(currentExecution.status),
            ]"
          >
            {{ currentExecution.status }}
          </span>
        </div>

        <!-- Output Console -->
        <div class="bg-autobot-bg-tertiary rounded-lg p-4 font-mono text-sm h-96 overflow-y-auto">
          <div
            v-for="(line, index) in currentExecution.output"
            :key="index"
            :class="[
              'whitespace-pre-wrap',
              line.startsWith('[SUCCESS]') ? 'text-autobot-success' :
              line.startsWith('[FAILED]') || line.startsWith('[ERROR]') ? 'text-autobot-error' :
              line.startsWith('[WARNING]') ? 'text-autobot-warning' :
              line.startsWith('[INFO]') ? 'text-autobot-info' :
              line.startsWith('TASK') ? 'text-autobot-info' :
              line.startsWith('PLAY') ? 'text-autobot-illus-2 font-bold' :
              line.includes('changed:') ? 'text-autobot-warning' :
              line.includes('ok:') ? 'text-autobot-success' :
              'text-autobot-text-tertiary'
            ]"
          >
            {{ line }}
          </div>
          <div
            v-if="currentExecution.status === 'running'"
            class="inline-block w-2 h-4 bg-autobot-border-strong animate-pulse ml-1"
          />
        </div>

        <!-- Error Display -->
        <BaseAlert v-if="currentExecution.error" variant="error" class="mt-4">
          <strong>{{ $t('infrastructureWizard.error') }}</strong> {{ currentExecution.error }}
        </BaseAlert>

        <!-- Completion Message -->
        <BaseAlert
          v-if="currentExecution.status === 'completed'"
          variant="success"
          class="mt-4"
          :title="$t('infrastructureWizard.infrastructureSetupCompletedSuccessfully')"
          :message="$t('infrastructureWizard.allTasksHaveBeen')"
        />
      </div>
    </div>

    <template #actions>
      <div class="flex w-full items-center justify-between">
        <button
          v-if="step > 1 && step < 3"
          @click="prevStep"
          class="btn btn-secondary"
          :disabled="isExecuting"
        >
          {{ $t('infrastructureWizard.back') }}
        </button>
        <div v-else></div>

        <div class="flex gap-3">
          <button
            v-if="currentExecution?.status === 'running'"
            @click="cancelExecution"
            class="btn btn-secondary text-autobot-error hover:bg-autobot-error-bg"
          >
            {{ $t('infrastructureWizard.cancelExecution') }}
          </button>
          <button
            @click="$emit('close')"
            class="btn btn-secondary"
            :disabled="currentExecution?.status === 'running'"
          >
            {{ isExecutionComplete ? $t('infrastructureWizard.close') : $t('infrastructureWizard.cancel') }}
          </button>
          <button
            v-if="step === 1"
            @click="nextStep"
            :disabled="!canProceedStep1"
            class="btn btn-primary"
          >
            {{ $t('infrastructureWizard.next') }}
          </button>
          <button
            v-else-if="step === 2"
            @click="execute"
            :disabled="!canProceedStep2 || isExecuting"
            class="btn btn-primary flex items-center gap-2"
          >
            <svg
              v-if="isExecuting"
              class="animate-spin w-4 h-4"
              fill="none"
              viewBox="0 0 24 24"
            >
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
            </svg>
            {{ isExecuting ? $t('infrastructureWizard.starting') : $t('infrastructureWizard.executePlaybook') }}
          </button>
        </div>
      </div>
    </template>
  </BaseModal>
</template>
