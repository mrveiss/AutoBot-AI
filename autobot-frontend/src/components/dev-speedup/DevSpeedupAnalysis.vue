<script setup lang="ts">
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** One folder, one analysis, one button (#20973). */

import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseSpinner } from '@autobot/ui'
import DevSpeedupFindings from '@/components/dev-speedup/DevSpeedupFindings.vue'
import {
  ANALYSIS_KINDS,
  ANALYSIS_TIMEOUT_MS,
  atLeast,
  emptyOutcome,
  useDevSpeedupAnalysis,
  type AnalysisKind,
} from '@/composables/useDevSpeedupAnalysis'

const { t } = useI18n()
const { state, run, cancel, reset } = useDevSpeedupAnalysis()
const folder = ref('')
const kind = ref<AnalysisKind>('patterns')
watch([folder, kind], () => reset())

const minutes = Math.round(ANALYSIS_TIMEOUT_MS / 60000)
const running = computed(() => state.value.status === 'running')
const canRun = computed(() => !!folder.value.trim() && !running.value)
const message = computed(() => ('message' in state.value ? state.value.message : ''))
const report = computed(() => (state.value.status === 'done' ? state.value.report : null))

/** The one line read out to a screen reader; the findings table is not a live region. */
const announcement = computed(() => {
  const { status } = state.value
  if (status === 'idle') return ''
  if (status === 'timeout') return t('views.devSpeedup.analysis.timedOut')
  if (status !== 'done') return t(`views.devSpeedup.analysis.${status}`)
  const done = report.value!
  const empty = emptyOutcome(done)
  if (empty) return t(`views.devSpeedup.analysis.${empty}`)
  return t('views.devSpeedup.analysis.finished', { count: atLeast(done, done.total, done.capped) })
})

function start() {
  if (canRun.value) run(kind.value, folder.value.trim())
}
</script>

<template>
  <div class="card dev-speedup-analysis">
    <div class="card-body flex flex-col gap-3">
      <h3 class="text-lg font-semibold">{{ $t('views.devSpeedup.analysis.title') }}</h3>
      <p class="text-sm">{{ $t('views.devSpeedup.analysis.description') }}</p>
      <form class="flex flex-wrap items-end gap-3" @submit.prevent="start">
        <BaseInput v-model="folder" class="flex-1" :label="$t('views.devSpeedup.analysis.folder')" />
        <select v-model="kind" class="field-select analysis-kind" :aria-label="$t('views.devSpeedup.analysis.kind')">
          <option v-for="option in ANALYSIS_KINDS" :key="option" :value="option">
            {{ $t(`views.devSpeedup.analysis.kinds.${option}`) }}
          </option>
        </select>
        <BaseButton size="sm" class="analysis-run" type="submit" :disabled="!canRun">
          {{ $t('views.devSpeedup.analysis.run') }}
        </BaseButton>
      </form>
      <p class="text-sm text-muted">
        {{ kind === 'duplicates' ? $t('views.devSpeedup.analysis.duplicatesNote') : $t('views.devSpeedup.analysis.indexNote') }}
        {{ $t('views.devSpeedup.analysis.waitNote', { minutes }) }}
      </p>

      <p class="sr-only analysis-announcement" aria-live="polite">{{ announcement }}</p>
      <div class="flex flex-col gap-3">
        <div v-if="running" class="flex items-center gap-3">
          <BaseSpinner />
          <span class="text-sm">{{ $t('views.devSpeedup.analysis.running') }}</span>
          <BaseButton size="sm" variant="ghost" class="analysis-cancel" @click="cancel">
            {{ $t('views.devSpeedup.analysis.cancel') }}
          </BaseButton>
        </div>
        <BaseAlert v-else-if="state.status === 'refused'" variant="warning" :title="$t('views.devSpeedup.analysis.refused')" :message="message" />
        <BaseAlert v-else-if="state.status === 'failed'" variant="error" :title="$t('views.devSpeedup.analysis.failed')" :message="message" />
        <BaseAlert v-else-if="state.status === 'timeout'" variant="warning" :message="$t('views.devSpeedup.analysis.timedOut')" />
        <p v-else-if="state.status === 'cancelled'" class="text-sm">{{ $t('views.devSpeedup.analysis.cancelled') }}</p>
        <DevSpeedupFindings v-else-if="report" :report="report" />
        <p v-else class="text-sm">{{ $t('views.devSpeedup.analysis.notRun') }}</p>

        <div v-if="state.status === 'failed' || state.status === 'timeout'">
          <BaseButton size="sm" variant="ghost" class="analysis-retry" @click="start">
            {{ $t('views.devSpeedup.analysis.retry') }}
          </BaseButton>
        </div>
      </div>
    </div>
  </div>
</template>
