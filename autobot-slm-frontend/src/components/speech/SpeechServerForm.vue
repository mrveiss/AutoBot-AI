<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Address and model id of the OpenAI-compatible speech server (#23314). Saving them does not choose it. -->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, HttpError } from '@autobot/ui'
import { useSpeechSetupApi, type SpeechServer, type SpeechSetup } from '@/composables/useSpeechSetupApi'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'

const props = defineProps<{ server: SpeechServer }>()
const emit = defineEmits<{ saved: [setup: SpeechSetup] }>()

const { t } = useI18n()
const api = useSpeechSetupApi()

const address = ref('')
const model = ref('')
const saving = ref(false)
const error = ref<string | null>(null)

watch(
  () => props.server,
  (server) => {
    address.value = server.base_url
    model.value = server.model_id
  },
  { immediate: true },
)

/** The server's refusals, by the code it answers with. */
const REFUSALS: Record<string, string> = { invalid_speech_server: 'invalid', speech_server_needs_https: 'needsHttps' }

function refusal(e: unknown): string {
  const known = e instanceof HttpError ? REFUSALS[String(e.detail)] : undefined
  const key = 'settings.admin.speechRecognitionSettings.server'
  return known ? t(`${key}.${known}`) : autobotApiErrorMessage(e, t(`${key}.failedToSave`))
}

async function save(): Promise<void> {
  const next = { base_url: address.value.trim(), model_id: model.value.trim() }
  error.value = null
  if (!next.base_url !== !next.model_id) {
    error.value = t('settings.admin.speechRecognitionSettings.server.bothNeeded')
    return
  }
  saving.value = true
  try {
    emit('saved', await api.saveServer(next))
  } catch (e: unknown) {
    error.value = refusal(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <form class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6 space-y-4" @submit.prevent="save">
    <h3 class="text-sm font-semibold text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.server.title') }}</h3>
    <p class="text-xs text-autobot-text-tertiary">{{ t('settings.admin.speechRecognitionSettings.server.hint') }}</p>
    <BaseAlert v-if="error" variant="error" :message="error" />
    <label class="block">
      <span class="block text-xs text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.server.address') }}</span>
      <input v-model="address" type="url" autocomplete="off" data-test="server-address" class="w-full bg-autobot-bg-primary border border-autobot-border rounded px-2 py-1 text-sm text-autobot-text-primary" />
    </label>
    <label class="block">
      <span class="block text-xs text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.server.model') }}</span>
      <input v-model="model" type="text" autocomplete="off" data-test="server-model" class="w-full bg-autobot-bg-primary border border-autobot-border rounded px-2 py-1 text-sm text-autobot-text-primary" />
    </label>
    <BaseButton data-test="server-save" type="submit" :disabled="saving">
      {{ t(`settings.admin.speechRecognitionSettings.${saving ? 'saving' : 'save'}`) }}
    </BaseButton>
  </form>
</template>
