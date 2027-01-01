<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- How speech is recognised (#24187) and who speaks (#23066). Nothing is chosen for the administrator. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, HttpError } from '@autobot/ui'
import SpeechModelsPanel from '@/components/speech/SpeechModelsPanel.vue'
import SpeechOutputChoice from '@/components/speech/SpeechOutputChoice.vue'
import SpeechServerForm from '@/components/speech/SpeechServerForm.vue'
import {
  useSpeechSetupApi,
  type SpeechOutputServer,
  type SpeechServer,
  type SpeechSetup,
} from '@/composables/useSpeechSetupApi'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'

const NOT_CONFIGURED = ''
const LOCAL = 'local'
const SERVER = 'openai_compatible'

const { t } = useI18n()
const api = useSpeechSetupApi()

const setup = ref<SpeechSetup | null>(null)
const picked = ref(NOT_CONFIGURED)
/** null: this account may not see it, or it could not be read. */
const server = ref<SpeechServer | null>(null)
const outputServer = ref<SpeechOutputServer | null>(null)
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

/** Where this choice sends audio, in words; the speech server by its saved address, never called local. */
function destination(provider: { id: string; name: string }): string {
  const key = 'settings.admin.speechRecognitionSettings'
  if (provider.id !== SERVER) return t(`${key}.externalHint`, { name: provider.name })
  if (!server.value) return t(`${key}.serverHiddenHint`)
  const address = server.value.base_url
  return address ? t(`${key}.serverHint`, { address }) : t(`${key}.serverUnsetHint`)
}

/** What *get* answers; null for an account that may not see it (403), and when it cannot be read, which is said. */
async function readSaved<T>(get: () => Promise<T>): Promise<T | null> {
  try {
    return (await get()) ?? null
  } catch (e: unknown) {
    if (e instanceof HttpError && e.status === 403) return null
    error.value = autobotApiErrorMessage(e, t('settings.admin.speechRecognitionSettings.failedToLoad'))
    return null
  }
}

async function loadServer(): Promise<void> {
  server.value = await readSaved(api.getServer)
}

/** Only from a backend that offers the speech server for speaking (#23066). */
async function loadOutputServer(): Promise<void> {
  const offered = setup.value?.output_providers?.some((provider) => provider.id === SERVER)
  outputServer.value = offered ? await readSaved(api.getOutputServer) : null
}

async function outputServerSaved(next: SpeechSetup) {
  setup.value = next // a recognition pick not yet saved stays picked
  await loadOutputServer()
}

async function serverSaved(next: SpeechSetup) {
  // a radio picked and not yet saved stays picked
  const pending = changed.value ? picked.value : null
  show(next)
  if (pending !== null) picked.value = pending
  await loadServer()
}

function show(next: SpeechSetup) {
  setup.value = next
  picked.value = next.choice ?? NOT_CONFIGURED
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    show(await api.getSetup())
    await loadServer()
    await loadOutputServer()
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
          <span class="block text-xs text-autobot-text-tertiary">{{ destination(provider) }}</span>
          <span v-if="!provider.configured && provider.id !== SERVER" class="block text-xs text-autobot-warning">{{ t('settings.admin.speechRecognitionSettings.noKey') }}</span>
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
      :server="outputServer"
      @save="saveOutput"
    />

    <SpeechServerForm v-if="setup && server" :server="server" @saved="serverSaved" />
    <SpeechServerForm v-if="setup && outputServer" direction="output" :server="outputServer" @saved="outputServerSaved" />

    <SpeechModelsPanel />
  </div>
</template>
