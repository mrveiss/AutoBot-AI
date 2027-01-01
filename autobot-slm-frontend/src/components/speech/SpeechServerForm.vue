<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The OpenAI-compatible speech server that recognises (#23314) or speaks (#23066): address and model id, and for
     speaking its voices and languages. Saving does not choose it. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, HttpError } from '@autobot/ui'
import {
  useSpeechSetupApi,
  type SpeechOutputServer,
  type SpeechServer,
  type SpeechSetup,
} from '@/composables/useSpeechSetupApi'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'

const props = withDefaults(
  defineProps<{ server: SpeechServer | SpeechOutputServer; direction?: 'recognition' | 'output' }>(),
  { direction: 'recognition' },
)
const emit = defineEmits<{ saved: [setup: SpeechSetup] }>()

const { t } = useI18n()
const api = useSpeechSetupApi()

const speaks = computed(() => props.direction === 'output')
/** Where this direction's words are, and the prefix of its test ids. */
const words = computed(() => `settings.admin.speechRecognitionSettings.${speaks.value ? 'outputServer' : 'server'}`)
const id = computed(() => (speaks.value ? 'output-server' : 'server'))

const address = ref('')
const model = ref('')
const voices = ref('')
const defaultVoice = ref('')
const languages = ref('')
const saving = ref(false)
const error = ref<string | null>(null)

const listed = (text: string) => text.split(',').map((name) => name.trim()).filter(Boolean)

watch(
  () => props.server,
  (server) => {
    address.value = server.base_url
    model.value = server.model_id
    const speaking = 'voices' in server ? server : null
    voices.value = speaking?.voices.join(', ') ?? ''
    defaultVoice.value = speaking?.default_voice ?? ''
    languages.value = speaking?.languages.join(', ') ?? ''
  },
  { immediate: true },
)

/** The server's refusals, by the code it answers with. */
const REFUSALS: Record<string, string> = { invalid_speech_server: 'invalid', speech_server_needs_https: 'needsHttps' }

function refusal(e: unknown): string {
  const known = e instanceof HttpError ? REFUSALS[String(e.detail)] : undefined
  return known ? t(`${words.value}.${known}`) : autobotApiErrorMessage(e, t(`${words.value}.failedToSave`))
}

/** What is to be saved; null when only a part of it was given. All empty removes the server. */
function entered(): SpeechServer | SpeechOutputServer | null {
  const server = { base_url: address.value.trim(), model_id: model.value.trim() }
  if (!speaks.value) return !server.base_url === !server.model_id ? server : null
  const next = {
    ...server,
    voices: listed(voices.value),
    default_voice: defaultVoice.value.trim(),
    languages: listed(languages.value),
  }
  const given = [next.base_url, next.model_id, next.voices.length, next.default_voice, next.languages.length]
  return given.every(Boolean) || !given.some(Boolean) ? next : null
}

async function save(): Promise<void> {
  const next = entered()
  error.value = null
  if (!next) {
    error.value = t(`${words.value}.bothNeeded`)
    return
  }
  saving.value = true
  try {
    emit('saved', 'voices' in next ? await api.saveOutputServer(next) : await api.saveServer(next))
  } catch (e: unknown) {
    error.value = refusal(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <form class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6 space-y-4" @submit.prevent="save">
    <h3 class="text-sm font-semibold text-autobot-text-primary">{{ t(`${words}.title`) }}</h3>
    <p class="text-xs text-autobot-text-tertiary">{{ t(`${words}.hint`) }}</p>
    <BaseAlert v-if="error" variant="error" :message="error" />
    <label class="block">
      <span class="block text-xs text-autobot-text-primary">{{ t(`${words}.address`) }}</span>
      <input v-model="address" type="url" autocomplete="off" :data-test="`${id}-address`" class="w-full bg-autobot-bg-primary border border-autobot-border rounded px-2 py-1 text-sm text-autobot-text-primary" />
    </label>
    <label class="block">
      <span class="block text-xs text-autobot-text-primary">{{ t(`${words}.model`) }}</span>
      <input v-model="model" type="text" autocomplete="off" :data-test="`${id}-model`" class="w-full bg-autobot-bg-primary border border-autobot-border rounded px-2 py-1 text-sm text-autobot-text-primary" />
    </label>
    <template v-if="speaks">
      <label class="block">
        <span class="block text-xs text-autobot-text-primary">{{ t(`${words}.voices`) }}</span>
        <input v-model="voices" type="text" autocomplete="off" :data-test="`${id}-voices`" class="w-full bg-autobot-bg-primary border border-autobot-border rounded px-2 py-1 text-sm text-autobot-text-primary" />
      </label>
      <label class="block">
        <span class="block text-xs text-autobot-text-primary">{{ t(`${words}.defaultVoice`) }}</span>
        <input v-model="defaultVoice" type="text" autocomplete="off" :data-test="`${id}-default-voice`" class="w-full bg-autobot-bg-primary border border-autobot-border rounded px-2 py-1 text-sm text-autobot-text-primary" />
      </label>
      <label class="block">
        <span class="block text-xs text-autobot-text-primary">{{ t(`${words}.languages`) }}</span>
        <input v-model="languages" type="text" autocomplete="off" :data-test="`${id}-languages`" class="w-full bg-autobot-bg-primary border border-autobot-border rounded px-2 py-1 text-sm text-autobot-text-primary" />
      </label>
    </template>
    <BaseButton :data-test="`${id}-save`" type="submit" :disabled="saving">
      {{ t(`settings.admin.speechRecognitionSettings.${saving ? 'saving' : 'save'}`) }}
    </BaseButton>
  </form>
</template>
