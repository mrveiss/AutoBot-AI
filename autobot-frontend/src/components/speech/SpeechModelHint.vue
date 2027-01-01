<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  Where a language is chosen, or a recording was made without its model: the language's speech model is not
  installed, and it is downloaded on the SLM's speech page (#24022, #24187). Give `language` to have the server
  asked, or `missing` where the page already knows. Nothing is said while it is unknown.
-->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { getSLMAdminUrl } from '@/config/ssot-config'
import { useUserStore } from '@/stores/useUserStore'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('SpeechModelHint')

interface OptionalModels {
  supported: boolean
  models: { language_codes: string[]; state: string }[]
}

const props = defineProps<{ language?: string; missing?: boolean }>()

const list = ref<OptionalModels | null>(null)
const code = computed(() => (props.language ?? '').trim().toLowerCase().split('-')[0])
const shown = computed(
  () =>
    props.missing ||
    (!!list.value?.supported &&
      list.value.models.some((m) => m.language_codes.includes(code.value) && m.state !== 'installed')),
)
const isAdmin = computed(() => useUserStore().isAdmin)
const settingsUrl = computed(() => `${getSLMAdminUrl()}/settings/admin/speech`)

// Asked only once there is a language to ask about.
watch(
  code,
  async (value) => {
    if (!value || list.value) return
    try {
      list.value = (await apiClient.get('/api/voice/speech-models')) as OptionalModels
    } catch (error) {
      logger.warn('Could not read the optional speech models', error)
    }
  },
  { immediate: true },
)
</script>

<template>
  <p v-if="shown" class="speech-model-hint" role="status">
    <span v-if="!missing">{{ $t('speechRecognition.modelMissing') }} </span>
    <a
      v-if="isAdmin"
      :href="settingsUrl"
      target="_blank"
      rel="noopener noreferrer"
      class="underline"
      data-testid="speech-model-slm-link"
    >{{ $t('speechRecognition.modelLink') }}</a>
    <span v-else>{{ $t('speechRecognition.modelAskAdministrator') }}</span>
  </p>
</template>
