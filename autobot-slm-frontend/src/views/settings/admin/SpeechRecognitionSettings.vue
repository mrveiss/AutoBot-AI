<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- How speech is recognised (#24187) and who speaks (#23066). Nothing is chosen for the administrator. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton } from '@autobot/ui'
import SpeechModelsPanel from '@/components/speech/SpeechModelsPanel.vue'
import SpeechOutputChoice from '@/components/speech/SpeechOutputChoice.vue'
import { useSpeechSetupApi, type SpeechSetup } from '@/composables/useSpeechSetupApi'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'

const NOT_CONFIGURED = ''
const LOCAL = 'local'

const { t } = useI18n()
const api = useSpeechSetupApi()

const setup = ref<SpeechSetup | null>(null)
const picked = ref(NOT_CONFIGURED)
const loading = ref(false)
const saving = ref(false)
const saved = ref(false)
const savingOutput = ref(false)
const outputSaved = ref(false)
const error = ref<string | null>(null)

const changed = computed(() => !!setup.value && picked.value !== (setup.value.choice ?? NOT_CONFIGURED))

/** A saved provider the list does not offer (set on the server) is still shown, and as external. */
const external = computed(() => {
  const providers = setup.value?.providers ?? []
  const choice = setup.value?.choice
  if (!choice || choice === LOCAL || providers.some((p) => p.id === choice)) return providers
  return [...providers, { id: choice, name: choice, configured: true, languages: [] }]
})

function show(next: SpeechSetup) {
  setup.value = next
  picked.value = next.choice ?? NOT_CONFIGURED
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    show(await api.getSetup())
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.speechRecognitionSettings.failedToLoad'))
  } finally {
    loading.value = false
  }
}

async function save(): Promise<void> {
  saving.value = true
  saved.value = false
  error.value = null
  try {
    show(await api.saveChoice(picked.value || null))
    saved.value = true
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.speechRecognitionSettings.failedToSave'))
  } finally {
    saving.value = false
  }
}

/** Saved apart from recognition: a pick there that is not saved yet stays as it is. */
async function saveOutput(choice: string | null): Promise<void> {
  savingOutput.value = true
  outputSaved.value = false
  error.value = null
  try {
    setup.value = await api.saveOutputChoice(choice)
    outputSaved.value = true
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.speechRecognitionSettings.failedToSave'))
  } finally {
    savingOutput.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-6">
    <BaseAlert v-if="error" variant="error" :message="error" />
    <BaseAlert v-if="outputSaved" variant="success" :message="t('settings.admin.speechRecognitionSettings.output.saved')" />
    <BaseAlert v-if="saved && !changed" variant="success" :message="t('settings.admin.speechRecognitionSettings.saved')" />

    <div>
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.title') }}</h2>
      <p class="text-sm text-autobot-text-tertiary mt-1">{{ t('settings.admin.speechRecognitionSettings.description') }}</p>
    </div>

    <BaseButton v-if="!setup && !loading" data-test="retry" @click="load">
      {{ t('settings.admin.speechRecognitionSettings.retry') }}
    </BaseButton>

    <fieldset v-if="setup" :disabled="saving" class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6 space-y-4">
      <legend class="sr-only">{{ t('settings.admin.speechRecognitionSettings.title') }}</legend>
      <label class="flex items-start gap-3">
        <input v-model="picked" type="radio" name="speech-choice" value="" data-test="choice-none" class="mt-1" />
        <span>
          <span class="block text-sm font-semibold text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.notConfigured') }}</span>
          <span class="block text-xs text-autobot-text-tertiary">{{ t('settings.admin.speechRecognitionSettings.notConfiguredHint') }}</span>
        </span>
      </label>
      <label class="flex items-start gap-3">
        <input v-model="picked" type="radio" name="speech-choice" value="local" data-test="choice-local" class="mt-1" />
        <span>
          <span class="block text-sm font-semibold text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.local') }}</span>
          <span class="block text-xs text-autobot-text-tertiary">{{ t('settings.admin.speechRecognitionSettings.localHint') }}</span>
        </span>
      </label>
      <label v-for="provider in external" :key="provider.id" class="flex items-start gap-3">
        <input v-model="picked" type="radio" name="speech-choice" :value="provider.id" :data-test="`choice-${provider.id}`" class="mt-1" />
        <span>
          <span class="block text-sm font-semibold text-autobot-text-primary">{{ provider.name }}</span>
          <span class="block text-xs text-autobot-text-tertiary">{{ t('settings.admin.speechRecognitionSettings.externalHint', { name: provider.name }) }}</span>
          <span v-if="!provider.configured" class="block text-xs text-autobot-warning">{{ t('settings.admin.speechRecognitionSettings.noKey') }}</span>
        </span>
      </label>
      <p class="text-xs text-autobot-text-tertiary">{{ t('settings.admin.speechRecognitionSettings.stillLocal') }}</p>
      <BaseButton data-test="save" :disabled="!changed || saving" @click="save">
        {{ t(`settings.admin.speechRecognitionSettings.${saving ? 'saving' : 'save'}`) }}
      </BaseButton>
    </fieldset>

    <SpeechOutputChoice
      v-if="setup?.output_providers"
      :choice="setup.output_choice ?? null"
      :providers="setup.output_providers"
      :saving="savingOutput"
      @save="saveOutput"
    />

    <SpeechModelsPanel />
  </div>
</template>
