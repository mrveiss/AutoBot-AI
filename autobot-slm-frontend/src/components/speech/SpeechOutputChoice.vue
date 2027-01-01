<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Who speaks: not configured, or a provider AutoBot offers (#23066). The parent saves. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'
import type { SpeechOutputProvider } from '@/composables/useSpeechSetupApi'

const NOT_CONFIGURED = ''
/** The providers on AutoBot's own servers; any other id is an external provider's. */
const OWN = ['local', 'offline']

const props = defineProps<{ choice: string | null; providers: SpeechOutputProvider[]; saving: boolean }>()
const emit = defineEmits<{ save: [choice: string | null] }>()

const { t } = useI18n()
const picked = ref(props.choice ?? NOT_CONFIGURED)
watch(() => props.choice, (choice) => (picked.value = choice ?? NOT_CONFIGURED))

const changed = computed(() => picked.value !== (props.choice ?? NOT_CONFIGURED))

const name = (id: string) => (OWN.includes(id) ? t(`settings.admin.speechRecognitionSettings.output.${id}`) : id)
const hint = (provider: SpeechOutputProvider) =>
  t(`settings.admin.speechRecognitionSettings.output.${provider.external ? 'external' : provider.id === 'offline' ? 'offline' : 'local'}Hint`, {
    name: name(provider.id),
    languages: provider.languages.join(', '),
  })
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
      </span>
    </label>
    <BaseButton data-test="output-save" :disabled="!changed || saving" @click="emit('save', picked || null)">
      {{ t(`settings.admin.speechRecognitionSettings.${saving ? 'saving' : 'save'}`) }}
    </BaseButton>
  </fieldset>
</template>
