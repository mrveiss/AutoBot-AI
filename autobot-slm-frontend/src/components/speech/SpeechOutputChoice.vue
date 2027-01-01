<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Who speaks: not configured, or a provider AutoBot offers (#23066). The parent saves. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'
import type { SpeechOutputProvider, SpeechOutputServer } from '@/composables/useSpeechSetupApi'

const NOT_CONFIGURED = ''
/** The providers with words of their own; any other id is an external provider's, shown as it is. */
const NAMED = ['local', 'offline', 'openai_compatible']
const SERVER = 'openai_compatible'

/** `server`: the saved speech server; null or absent when this account may not see it. */
const props = defineProps<{
  choice: string | null
  providers: SpeechOutputProvider[]
  saving: boolean
  server?: SpeechOutputServer | null
}>()
const emit = defineEmits<{ save: [choice: string | null] }>()

const { t } = useI18n()
const picked = ref(props.choice ?? NOT_CONFIGURED)
watch(() => props.choice, (choice) => (picked.value = choice ?? NOT_CONFIGURED))

const changed = computed(() => picked.value !== (props.choice ?? NOT_CONFIGURED))

const name = (id: string) => (NAMED.includes(id) ? t(`settings.admin.speechRecognitionSettings.output.${id}`) : id)
const KEY = 'settings.admin.speechRecognitionSettings.output'

/** Where the speech server sends the text, in words: by its saved address, never called local. */
function serverHint(languages: string, configured?: boolean): string {
  // not set up is said as such, also to an account that may not see the address
  if (!props.server) {
    return configured === false ? t(`${KEY}.serverUnsetHiddenHint`) : t(`${KEY}.serverHiddenHint`, { languages })
  }
  const address = props.server.base_url
  return address ? t(`${KEY}.serverHint`, { address, languages }) : t(`${KEY}.serverUnsetHint`)
}

function hint(provider: SpeechOutputProvider): string {
  const languages = provider.languages.join(', ')
  if (provider.id === SERVER) return serverHint(languages, provider.configured)
  const kind = provider.external ? 'external' : provider.id === 'offline' ? 'offline' : 'local'
  return t(`${KEY}.${kind}Hint`, { name: name(provider.id), languages })
}
</script>

<template>
  <fieldset :disabled="saving" class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6 space-y-4">
    <legend class="sr-only">{{ t('settings.admin.speechRecognitionSettings.output.title') }}</legend>
    <h3 class="text-base font-semibold text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.output.title') }}</h3>
    <label class="flex items-start gap-3">
      <input v-model="picked" type="radio" name="speech-output-choice" value="" data-test="output-none" class="mt-1" />
      <span>
        <span class="block text-sm font-semibold text-autobot-text-primary">{{ t('settings.admin.speechRecognitionSettings.notConfigured') }}</span>
        <span class="block text-xs text-autobot-text-tertiary">{{ t('settings.admin.speechRecognitionSettings.output.notConfiguredHint') }}</span>
      </span>
    </label>
    <label v-for="provider in providers" :key="provider.id" class="flex items-start gap-3">
      <input v-model="picked" type="radio" name="speech-output-choice" :value="provider.id" :data-test="`output-${provider.id}`" class="mt-1" />
      <span>
        <span class="block text-sm font-semibold text-autobot-text-primary">{{ name(provider.id) }}</span>
        <span class="block text-xs text-autobot-text-tertiary">{{ hint(provider) }}</span>
        <span v-if="provider.installed === false" :data-test="`output-missing-${provider.id}`" class="block text-xs text-autobot-warning">
          {{ t('settings.admin.speechRecognitionSettings.output.notInstalled') }}
        </span>
        <span v-if="provider.configured === false" :data-test="`output-unset-${provider.id}`" class="block text-xs text-autobot-warning">
          {{ t('settings.admin.speechRecognitionSettings.output.notSetUp') }}
        </span>
      </span>
    </label>
    <BaseButton data-test="output-save" :disabled="!changed || saving" @click="emit('save', picked || null)">
      {{ t(`settings.admin.speechRecognitionSettings.${saving ? 'saving' : 'save'}`) }}
    </BaseButton>
  </fieldset>
</template>
