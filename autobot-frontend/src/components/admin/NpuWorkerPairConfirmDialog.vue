<template>
  <BaseModal
    :model-value="modelValue"
    :title="t('admin.npuWorkerPair.title')"
    size="sm"
    :width="480"
    :scrollable="false"
    class="pair-confirm-dialog"
    :close-label="t('ui.modal.closeDialog')"
    @close="cancel"
  >
    <div class="pair-confirm-body">
          <p class="pair-confirm-worker-id">
            <i18n-t keypath="admin.npuWorkerPair.pairedSuccessfully" tag="span">
              <template #workerId><code>{{ pairResult.worker_id }}</code></template>
            </i18n-t>
          </p>

          <div class="pair-confirm-profile-section">
            <div class="pair-confirm-label-row">
              <label :for="selectId" class="pair-confirm-label">{{ t('admin.npuWorkerPair.workerProfile') }}</label>
              <div
                v-if="pairResult.capabilities_summary"
                class="pair-confirm-tooltip-wrap"
              >
                <button
                  type="button"
                  class="pair-confirm-why-btn"
                  :aria-describedby="tooltipId"
                  @mouseenter="tooltipVisible = true"
                  @mouseleave="tooltipVisible = false"
                  @focus="tooltipVisible = true"
                  @blur="tooltipVisible = false"
                >
                  {{ t('admin.npuWorkerPair.why') }}
                </button>
                <div
                  v-if="tooltipVisible"
                  :id="tooltipId"
                  role="tooltip"
                  class="pair-confirm-tooltip"
                >
                  {{ pairResult.capabilities_summary }}
                </div>
              </div>
            </div>

            <select
              :id="selectId"
              v-model="selectedProfile"
              class="pair-confirm-select"
            >
              <option
                v-for="option in PROFILE_OPTIONS"
                :key="option.value"
                :value="option.value"
              >
                {{ option.label }}
                <template v-if="option.value === pairResult.recommended_profile"> {{ t('admin.npuWorkerPair.recommended') }}</template>
              </option>
            </select>

            <p
              v-if="isManualOverride"
              class="pair-confirm-override-note"
            >
              {{ t('admin.npuWorkerPair.manualOverride') }}
            </p>
          </div>
    </div>
    <template #actions>
      <BaseButton
        class="pair-confirm-btn-cancel"
        variant="secondary"
        data-autofocus
        @click="cancel"
      >
        {{ t('common.cancel') }}
      </BaseButton>
      <BaseButton class="pair-confirm-btn-confirm" variant="primary" @click="confirm">{{ t('admin.npuWorkerPair.saveProfile') }}</BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { ref, computed, watch, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, BaseModal } from '@autobot/ui'
import type { NpuWorkerPairResult, NpuWorkerProfile } from '@/composables/useNpuWorkers'

// ---------------------------------------------------------------------------
// Props / Emits
// ---------------------------------------------------------------------------

const props = defineProps<{
  modelValue: boolean
  pairResult: NpuWorkerPairResult
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  confirm: [payload: { workerId: string; profile: NpuWorkerProfile }]
  cancel: []
}>()

// ---------------------------------------------------------------------------
// IDs
// ---------------------------------------------------------------------------

const { t } = useI18n()

const PROFILE_OPTIONS = computed<Array<{ value: NpuWorkerProfile; label: string }>>(() => [
  { value: 'inference', label: t('admin.npuWorkerPair.profiles.inference') },
  { value: 'embedding', label: t('admin.npuWorkerPair.profiles.embedding') },
  { value: 'mixed', label: t('admin.npuWorkerPair.profiles.mixed') },
  { value: 'relay', label: t('admin.npuWorkerPair.profiles.relay') },
])

const _uid = useId()
const selectId = `npu-pair-profile-${_uid}`
const tooltipId = `npu-pair-tooltip-${_uid}`

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

const tooltipVisible = ref(false)

const selectedProfile = ref<NpuWorkerProfile>(
  props.pairResult.recommended_profile ?? 'inference'
)

const isManualOverride = computed(
  () =>
    props.pairResult.recommended_profile !== null &&
    selectedProfile.value !== props.pairResult.recommended_profile
)

// Reset profile to the recommendation when the dialog opens
watch(
  () => props.modelValue,
  (visible) => {
    if (visible) {
      selectedProfile.value = props.pairResult.recommended_profile ?? 'inference'
    }
  }
)

// ---------------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------------

function confirm() {
  emit('confirm', { workerId: props.pairResult.worker_id, profile: selectedProfile.value })
  emit('update:modelValue', false)
}

function cancel() {
  emit('cancel')
  emit('update:modelValue', false)
}
</script>

<style scoped>
.pair-confirm-body {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.pair-confirm-worker-id {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin: 0;
}

.pair-confirm-worker-id code {
  font-family: var(--font-mono);
  background: var(--bg-secondary);
  padding: 0 var(--spacing-1);
  border-radius: var(--radius-sm);
}

/* Profile section */
.pair-confirm-profile-section {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}

.pair-confirm-label-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.pair-confirm-label {
  font-size: var(--text-sm);
  font-weight: var(--font-medium);
  color: var(--text-primary);
}

/* Tooltip */
.pair-confirm-tooltip-wrap {
  position: relative;
}

.pair-confirm-why-btn {
  background: none;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  font-size: var(--text-xs);
  color: var(--text-secondary);
  cursor: pointer;
  padding: 1px var(--spacing-2);
  line-height: 1.4;
}

.pair-confirm-why-btn:hover,
.pair-confirm-why-btn:focus-visible {
  color: var(--color-primary);
  border-color: var(--color-primary);
  outline: none;
}

.pair-confirm-tooltip {
  position: absolute;
  bottom: calc(100% + var(--spacing-2));
  left: 50%;
  transform: translateX(-50%);
  background: var(--bg-overlay-dark);
  color: var(--text-inverse);
  font-size: var(--text-xs);
  padding: var(--spacing-2) var(--spacing-3);
  border-radius: var(--radius-md);
  white-space: nowrap;
  max-width: 280px;
  white-space: normal;
  z-index: var(--z-tooltip);
  pointer-events: none;
}

.pair-confirm-select {
  padding: var(--spacing-2) var(--spacing-3);
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
  background: var(--bg-secondary);
  color: var(--text-primary);
  font-size: var(--text-sm);
  width: 100%;
  cursor: pointer;
}

.pair-confirm-select:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.pair-confirm-override-note {
  font-size: var(--text-xs);
  color: var(--color-warning);
  margin: 0;
}
</style>
