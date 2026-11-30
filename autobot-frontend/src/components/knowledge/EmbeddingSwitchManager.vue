<template>
  <div class="flex flex-col gap-3">
    <div class="flex items-center justify-between">
      <h3>
        <Icon name="database" />
        {{ $t('knowledge.embeddingSwitch.title') }}
      </h3>
      <BaseButton variant="primary" size="sm" :disabled="busy" :loading="busy" @click="load">
        {{ $t('knowledge.embeddingSwitch.refresh') }}
      </BaseButton>
    </div>
    <p>{{ $t('knowledge.embeddingSwitch.description') }}</p>

    <BaseAlert v-if="error" variant="error" :message="error" data-testid="switch-error" />
    <BaseAlert
      v-if="pollError"
      variant="warning"
      :message="pollError"
      data-testid="switch-poll-error"
    />
    <BaseAlert
      v-if="status?.lock_unknown"
      variant="warning"
      :message="$t('knowledge.embeddingSwitch.lockUnknown')"
      data-testid="switch-lock-unknown"
    />

    <div class="flex flex-wrap items-center gap-3" data-testid="switch-status">
      <BaseBadge>{{ $t(`knowledge.embeddingSwitch.states.${stateKey}`) }}</BaseBadge>
      <span v-if="activeModel">
        {{ $t('knowledge.embeddingSwitch.currentModel', { model: activeModel }) }}
      </span>
      <span v-if="status?.model">
        {{ $t('knowledge.embeddingSwitch.targetModel', { model: status.model }) }}
      </span>
      <p v-if="state === 'orphaned'" data-testid="orphaned-hint">
        {{ $t('knowledge.embeddingSwitch.orphanedHint', { setting: CLAIM_TTL_SETTING }) }}
      </p>
      <p v-if="status?.reason">{{ status.reason }}</p>
      <template v-if="isActive && (status?.total ?? 0) > 0">
        <BaseProgress :value="percent" :label="$t('knowledge.embeddingSwitch.progressLabel')" />
        <span>
          {{ $t('knowledge.embeddingSwitch.progress', progressParams) }}
        </span>
      </template>
    </div>

    <div class="flex flex-wrap items-center gap-3">
      <template v-if="!isRunning">
        <BaseSelectMenu
          v-model="selectedModel"
          :options="modelOptions"
          :label="$t('knowledge.embeddingSwitch.modelLabel')"
          :placeholder="$t('knowledge.embeddingSwitch.modelPlaceholder')"
          :disabled="busy"
        />
        <BaseButton
          variant="error"
          size="sm"
          :disabled="busy || !selectedModel"
          @click="confirmStart"
        >
          {{ $t('knowledge.embeddingSwitch.start') }}
        </BaseButton>
      </template>
      <BaseButton
        v-if="isActive"
        variant="outline"
        size="sm"
        :disabled="busy"
        @click="cancelSwitch"
      >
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
  'idle',
  'building',
  'settling',
  'completed',
  'completed_with_warnings',
  'failed',
  'cancelled',
  'stale',
  'orphaned',
]

const { t } = useI18n()
const { confirm } = useConfirmDialog()
const {
  status,
  models,
  activeModel,
  error,
  pollError,
  busy,
  state,
  isActive,
  isRunning,
  percent,
  startSwitch,
  cancelSwitch,
  load,
} = useEmbeddingSwitch()

const progressParams = computed(() => ({
  done: status.value?.done,
  total: status.value?.total,
  failed: status.value?.failed,
}))

const selectedModel = ref('')
const stateKey = computed(() => (KNOWN_STATES.includes(state.value) ? state.value : 'unknown'))
const modelOptions = computed(() =>
  models.value
    .filter((m) => !m.active)
    .map((m) => ({ value: m.name, label: m.name, disabled: !m.available })),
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
