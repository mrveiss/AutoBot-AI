<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The setup wizard's optional speech recognition choice (#24187). Skipping it saves nothing. -->
<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'
import SpeechRecognitionSettings from '@/views/settings/admin/SpeechRecognitionSettings.vue'

const { t } = useI18n()
const state = ref<'offered' | 'open' | 'skipped'>('offered')
</script>

<template>
  <section class="speech-step text-left space-y-3 my-4">
    <h3 class="text-sm font-semibold text-autobot-text-primary">{{ t('setupWizardView.speech.title') }}</h3>
    <p class="text-sm text-autobot-text-tertiary">{{ t(`setupWizardView.speech.${state === 'skipped' ? 'later' : 'intro'}`) }}</p>
    <div v-if="state === 'offered'" class="flex gap-2">
      <BaseButton data-test="speech-setup" @click="state = 'open'">{{ t('setupWizardView.speech.setUp') }}</BaseButton>
      <BaseButton data-test="speech-skip" variant="secondary" @click="state = 'skipped'">{{ t('setupWizardView.speech.skip') }}</BaseButton>
    </div>
    <SpeechRecognitionSettings v-if="state === 'open'" />
  </section>
</template>
