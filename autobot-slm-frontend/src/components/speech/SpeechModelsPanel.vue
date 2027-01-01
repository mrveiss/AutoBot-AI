<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The optional speech models: size and licence first, downloaded and removed only on a click (#24022, #24187). -->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, formatBytes, isHttpError } from '@autobot/ui'
import { useSpeechSetupApi, type SpeechModelList } from '@/composables/useSpeechSetupApi'

/** How often a running download's progress is asked for, and a failed read is tried again. */
const POLL_MS = 2000
const RETRY_MS = 10000
/** The reasons the server gives; anything else reads as a general failure. */
const REASONS = [
  'no_network',
  'blocked_address',
  'disk_full',
  'checksum',
  'not_writable',
  'server',
  'busy',
  'in_use',
  'installed',
  'not_running',
  'unavailable',
]

const { t, locale } = useI18n()
const api = useSpeechSetupApi()

const list = ref<SpeechModelList | null>(null)
const refusal = ref('')
const loadFailed = ref(false)
const unsupported = ref(false) // this AutoBot has no model list: asking again changes nothing
let timer: ReturnType<typeof setTimeout> | null = null
let disposed = false

const shown = computed(() => !!list.value?.supported && list.value.models.length > 0)

function reason(code: string): string {
  return t(`settings.admin.speechRecognitionSettings.reason.${REASONS.includes(code) ? code : 'failed'}`)
}

function languageName(code: string): string {
  return new Intl.DisplayNames([locale.value], { type: 'language' }).of(code) ?? code
}

function schedule() {
  if (timer) clearTimeout(timer)
  timer = null
  if (disposed) return
  if (list.value?.models.some((m) => m.state === 'downloading')) timer = setTimeout(load, POLL_MS)
  else if (loadFailed.value) timer = setTimeout(load, RETRY_MS)
}

async function load(): Promise<void> {
  try {
    list.value = await api.listModels()
    loadFailed.value = false
  } catch (e: unknown) {
    unsupported.value = isHttpError(e) && e.status === 404
    loadFailed.value = !unsupported.value
  }
  schedule()
}

function remove(model: SpeechModelList['models'][number]): void {
  const question = t('settings.admin.speechRecognitionSettings.confirmRemove', {
    model: model.model_id,
    size: formatBytes(model.size_bytes),
  })
  if (confirm(question)) void change(api.removeModel, model.model_id)
}

async function change(action: (modelId: string) => Promise<void>, modelId: string): Promise<void> {
  refusal.value = ''
  try {
    await action(modelId)
  } catch (e: unknown) {
    // A 403 carries the server's own sentence: why this account cannot, and what to do (#24187).
    if (isHttpError(e) && e.status === 403 && e.detail) refusal.value = String(e.detail)
    else refusal.value = reason(isHttpError(e) ? String(e.detail ?? '') : 'no_network')
  }
  await load()
}

onMounted(load)
onBeforeUnmount(() => {
  disposed = true
  if (timer) clearTimeout(timer)
})
</script>

<template>
  <p v-if="unsupported" data-test="models-unsupported" class="text-sm text-autobot-text-secondary">
    {{ t('settings.admin.speechRecognitionSettings.modelsUnsupported') }}
  </p>
  <div v-if="loadFailed" data-test="models-unread" role="alert" class="space-y-2">
    <p class="text-sm text-autobot-text-secondary">{{ t('settings.admin.speechRecognitionSettings.modelsFailed') }}</p>
    <BaseButton data-test="models-retry" @click="load">{{ t('settings.admin.speechRecognitionSettings.retry') }}</BaseButton>
  </div>
  <section v-if="shown && list" data-test="models" class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6 space-y-3">
    <h3 class="text-sm font-semibold text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.modelsTitle') }}</h3>
    <p class="text-xs text-autobot-text-tertiary">{{ t('settings.admin.speechRecognitionSettings.modelsHint') }}</p>
    <p class="text-sm text-autobot-text-secondary">{{ t('settings.admin.speechRecognitionSettings.freeSpace', { size: formatBytes(list.free_bytes) }) }}</p>
    <p v-if="!list.cache_writable" role="alert" class="text-sm text-autobot-warning">{{ reason('not_writable') }}</p>
    <p v-if="refusal" role="alert" data-test="refusal" class="text-sm text-autobot-warning">{{ refusal }}</p>
    <ul class="space-y-3">
      <li v-for="model in list.models" :key="model.model_id" class="border border-autobot-border rounded-lg p-4 space-y-1">
        <p class="text-sm font-semibold text-autobot-text-primary">{{ languageName(model.language) }}</p>
        <p class="text-sm text-autobot-text-secondary">{{ model.model_id }}</p>
        <p class="text-sm text-autobot-text-secondary">
          {{ t('settings.admin.speechRecognitionSettings.details', { size: formatBytes(model.size_bytes), license: model.license }) }}
        </p>
        <p class="text-sm text-autobot-text-tertiary">{{ t(`settings.admin.speechRecognitionSettings.state.${model.state}`) }}</p>
        <template v-if="model.state === 'downloading' || model.state === 'stopped'">
          <progress :value="model.done_bytes" :max="model.size_bytes" :aria-label="t('settings.admin.speechRecognitionSettings.progress')" />
          <p class="text-xs text-autobot-text-tertiary">
            {{ t('settings.admin.speechRecognitionSettings.done', { done: formatBytes(model.done_bytes), size: formatBytes(model.size_bytes) }) }}
          </p>
        </template>
        <p v-if="model.state === 'failed'" role="alert" class="text-sm text-autobot-warning">{{ reason(model.error) }}</p>
        <BaseButton v-if="model.state === 'downloading'" data-test="stop" @click="change(api.stopDownload, model.model_id)">
          {{ t('settings.admin.speechRecognitionSettings.stop') }}
        </BaseButton>
        <BaseButton
          v-else-if="model.state !== 'installed'"
          data-test="download"
          :disabled="!list.cache_writable"
          @click="change(api.downloadModel, model.model_id)"
        >
          {{ t(`settings.admin.speechRecognitionSettings.${model.state === 'not_installed' ? 'download' : 'continue'}`) }}
        </BaseButton>
        <BaseButton
          v-if="model.state !== 'downloading' && model.state !== 'not_installed'"
          data-test="remove"
          :disabled="!list.cache_writable"
          @click="remove(model)"
        >
          {{ t('settings.admin.speechRecognitionSettings.remove') }}
        </BaseButton>
      </li>
    </ul>
  </section>
</template>
