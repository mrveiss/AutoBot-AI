<template>
  <div class="embedding-switch-manager">
    <div class="manager-header">
      <h3>
        <Icon name="database" />
        {{ $t('knowledge.embeddingSwitch.title') }}
      </h3>
      <BaseButton variant="primary" size="sm" :disabled="busy" :loading="busy" @click="load">
        {{ $t('knowledge.embeddingSwitch.refresh') }}
      </BaseButton>
    </div>
    <p class="description">{{ $t('knowledge.embeddingSwitch.description') }}</p>

    <BaseAlert v-if="error" variant="error" :message="error" class="switch-error" />
    <BaseAlert
      v-if="status?.lock_unknown"
      variant="warning"
      :message="$t('knowledge.embeddingSwitch.lockUnknown')"
      class="switch-lock-unknown"
    />

    <div class="switch-status" data-testid="switch-status">
      <BaseBadge>{{ $t(`knowledge.embeddingSwitch.states.${stateKey}`) }}</BaseBadge>
      <span v-if="activeModel" class="model-line">
        {{ $t('knowledge.embeddingSwitch.currentModel', { model: activeModel }) }}
      </span>
      <span v-if="status?.model" class="model-line">
        {{ $t('knowledge.embeddingSwitch.targetModel', { model: status.model }) }}
      </span>
      <p v-if="state === 'orphaned'" class="orphaned-hint">
        {{ $t('knowledge.embeddingSwitch.orphanedHint', { setting: CLAIM_TTL_SETTING }) }}
      </p>
      <p v-if="status?.reason" class="reason">{{ status.reason }}</p>
      <template v-if="isActive && (status?.total ?? 0) > 0">
        <BaseProgress :value="percent" :label="$t('knowledge.embeddingSwitch.progressLabel')" />
        <span class="progress-counts">
          {{ $t('knowledge.embeddingSwitch.progress', { done: status?.done, total: status?.total, failed: status?.failed }) }}
        </span>
      </template>
    </div>

    <div class="switch-actions">
      <template v-if="!isRunning">
        <BaseSelectMenu
          v-model="selectedModel"
          :options="modelOptions"
          :label="$t('knowledge.embeddingSwitch.modelLabel')"
          :placeholder="$t('knowledge.embeddingSwitch.modelPlaceholder')"
          :disabled="busy"
        />
        <BaseButton variant="error" size="sm" :disabled="busy || !selectedModel" @click="confirmStart">
          {{ $t('knowledge.embeddingSwitch.start') }}
        </BaseButton>
      </template>
      <BaseButton v-if="isActive" variant="outline" size="sm" :disabled="busy" @click="cancelSwitch">
        {{ $t('knowledge.embeddingSwitch.cancel') }}
      </BaseButton>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Icon from '@/components/ui/Icon.vue'
import { BaseAlert, BaseBadge, BaseButton, BaseProgress, BaseSelectMenu } from '@autobot/ui'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useEmbeddingSwitch } from '@/composables/knowledge/useEmbeddingSwitch'

/** The environment setting that bounds how long a switch claim outlives its owner (backend SWITCH_STALE_S). */
const CLAIM_TTL_SETTING = 'AUTOBOT_EMBEDDING_SWITCH_STALE_SECONDS'
const KNOWN_STATES = [
  'idle', 'building', 'settling', 'completed', 'completed_with_warnings', 'failed', 'cancelled', 'stale', 'orphaned',
]

const { t } = useI18n()
const { confirm } = useConfirmDialog()
const { status, models, activeModel, error, busy, state, isActive, isRunning, percent, startSwitch, cancelSwitch, load } =
  useEmbeddingSwitch()

const selectedModel = ref('')
const stateKey = computed(() => (KNOWN_STATES.includes(state.value) ? state.value : 'unknown'))
const modelOptions = computed(() =>
  models.value.filter((m) => !m.active).map((m) => ({ value: m.name, label: m.name, disabled: !m.available })),
)

async function confirmStart(): Promise<void> {
  const model = selectedModel.value
  const ok = await confirm({
    title: t('knowledge.embeddingSwitch.confirmTitle'),
    message: t('knowledge.embeddingSwitch.confirmMessage', { model }),
  })
  if (ok) await startSwitch(model)
}
</script>

<style scoped>
.embedding-switch-manager {
  background: var(--bg-primary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  padding: var(--spacing-4);
}
.manager-header,
.switch-actions,
.switch-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--spacing-3);
}
.manager-header {
  justify-content: space-between;
}
.description,
.model-line,
.progress-counts,
.reason,
.orphaned-hint {
  color: var(--text-secondary);
}
.switch-actions,
.switch-status {
  margin-top: var(--spacing-3);
}
</style>
