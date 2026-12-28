<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  Speech recognition is set up once, in the SLM admin pages (#24187). Where this application needs it, this says
  when it is not configured and links there; a user who may not change it is told to ask an administrator. With
  `showState` it also says, when configured, whether audio leaves AutoBot. Nothing is said while that is unknown.
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { BaseAlert } from '@autobot/ui'
import { getSLMAdminUrl } from '@/config/ssot-config'
import { useUserStore } from '@/stores/useUserStore'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('SpeechRecognitionNotice')

const props = defineProps<{ showState?: boolean }>()

// It sits inside many panels: the user store is asked for, and `$t` used, only once there is something to say.
const isAdmin = computed(() => useUserStore().isAdmin)
const status = ref<{ configured: boolean; external: boolean } | null>(null)

const settingsUrl = computed(() => `${getSLMAdminUrl()}/settings/admin/speech`)
const shown = computed(() => !!status.value && (props.showState || !status.value.configured))
const messageKey = computed(() => {
  if (!status.value?.configured) return 'speechRecognition.notConfigured'
  return status.value.external ? 'speechRecognition.external' : 'speechRecognition.local'
})

onMounted(async () => {
  try {
    status.value = (await apiClient.get('/api/voice/speech-setup/status')) as { configured: boolean; external: boolean }
  } catch (error) {
    logger.warn('Could not read whether speech recognition is configured', error)
  }
})
</script>

<template>
  <BaseAlert
    v-if="shown && status"
    :variant="status.configured ? 'info' : 'warning'"
    size="compact"
    data-testid="speech-recognition-notice"
  >
    <p class="m-0">{{ $t(messageKey) }}</p>
    <a
      v-if="isAdmin"
      :href="settingsUrl"
      target="_blank"
      rel="noopener noreferrer"
      class="underline"
      data-testid="speech-recognition-slm-link"
    >{{ $t('speechRecognition.configureLink') }}</a>
    <p v-else class="m-0" data-testid="speech-recognition-admin-note">{{ $t('speechRecognition.askAdministrator') }}</p>
  </BaseAlert>
</template>
