<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * ServiceLogsModal - the journal tail of one service on one node.
 *
 * Extracted from NodeServicesPanel (#16245) so the Redis panel shows the same
 * view. Open while `serviceName` is set; fetches
 * GET /nodes/{nodeId}/services/{serviceName}/logs each time it opens.
 */

import { ref, watch } from 'vue'
import { BaseModal, createLogger, BaseSpinner } from '@autobot/ui'
import { useSlmApi } from '@/composables/useSlmApi'

const props = withDefaults(
  defineProps<{
    nodeId: string
    serviceName: string | null
    lines?: number
  }>(),
  { lines: 100 },
)

const emit = defineEmits<{ close: [] }>()

const api = useSlmApi()
const logger = createLogger('ServiceLogsModal')

const logsContent = ref('')
const isLoading = ref(false)
const loadFailed = ref(false)

async function loadLogs(serviceName: string): Promise<void> {
  logsContent.value = ''
  loadFailed.value = false
  isLoading.value = true
  try {
    const response = await api.getServiceLogs(props.nodeId, serviceName, { lines: props.lines })
    logsContent.value = response.logs
  } catch (error) {
    logger.error('Failed to fetch logs:', error)
    loadFailed.value = true
  } finally {
    isLoading.value = false
  }
}

watch(
  () => props.serviceName,
  (serviceName) => {
    if (serviceName) loadLogs(serviceName)
  },
  { immediate: true },
)
</script>

<template>
  <BaseModal
    v-if="serviceName"
    :model-value="true"
    :title="$t('fleet.serviceLogsModal.title', { service: serviceName })"
    width="56rem"
    :close-label="$t('fleet.serviceLogsModal.close')"
    @close="emit('close')"
  >
    <div class="overflow-auto p-4 bg-autobot-bg-tertiary rounded">
      <div v-if="isLoading" class="flex items-center justify-center py-12 text-autobot-text-tertiary">
        <BaseSpinner size="md" class="mr-2" />
        {{ $t('fleet.serviceLogsModal.loading') }}
      </div>
      <p v-else-if="loadFailed" class="text-sm text-autobot-error">{{ $t('fleet.serviceLogsModal.loadFailed') }}</p>
      <pre v-else class="text-sm text-autobot-success font-mono whitespace-pre-wrap">{{ logsContent }}</pre>
    </div>

    <template #actions>
      <button
        @click="emit('close')"
        class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-md hover:bg-autobot-bg-hover"
      >
        {{ $t('fleet.serviceLogsModal.close') }}
      </button>
    </template>
  </BaseModal>
</template>
