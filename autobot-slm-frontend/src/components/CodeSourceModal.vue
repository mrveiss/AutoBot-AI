<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * Code Source Assignment Modal (Issue #779)
 *
 * Allows selecting a node to serve as the code source for the fleet.
 *
 * The code-source POST is migrated onto the canonical `slmApiClient` (#12420
 * Phase 2): it resolves the base URL via `getSlmApiBase()`, injects the SLM
 * bearer token, and centrally handles 401 — replacing the local axios instance
 * and request interceptor. Node loading flows through the fleet store.
 */

import { ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseModal, createLogger, httpErrorText } from '@autobot/ui'
import { useFleetStore } from '@/stores/fleet'
import slmApiClient from '@/utils/ApiClient'
import { isUnanswered } from '@/utils/requestFailure'
import type { SLMNode } from '@/types/slm'

const logger = createLogger('CodeSourceModal')
const { t } = useI18n()
const fleetStore = useFleetStore()

const props = defineProps<{
  currentNodeId?: string
  currentRepoPath?: string
  currentBranch?: string
}>()

const emit = defineEmits<{
  close: []
  saved: []
}>()

const isEditing = Boolean(props.currentNodeId)

const nodes = ref<SLMNode[]>([])
const selectedNodeId = ref(props.currentNodeId ?? '')
const repoPath = ref(props.currentRepoPath ?? '/opt/autobot/code_source')
const branch = ref(props.currentBranch ?? 'main')
const isLoading = ref(true)
const isSaving = ref(false)
const error = ref<string | null>(null)

onMounted(async () => {
  try {
    // The one node-list fetch, through the fleet store (Issue #860, #21584)
    await fleetStore.fetchNodes() // a partial read is kept and announced once by the shell
    nodes.value = fleetStore.nodeList
  } catch (e: unknown) {
    const fallback = t('codeSourceModal.failedToLoadNodes')
    error.value = isUnanswered(e) ? fallback : httpErrorText(e, fallback) // the server's own reason first (#860)
    logger.error('Failed to load nodes:', e)
  } finally {
    isLoading.value = false
  }
})

async function handleAssign(): Promise<void> {
  if (!selectedNodeId.value) return

  isSaving.value = true
  error.value = null

  try {
    await slmApiClient.post('/code-source/assign', {
      node_id: selectedNodeId.value,
      repo_path: repoPath.value,
      branch: branch.value,
    })
    emit('saved')
    emit('close')
  } catch (e: unknown) {
    error.value = isUnanswered(e)
      ? t('codeSourceModal.assignUnanswered')
      : httpErrorText(e, t('codeSourceModal.failedToAssign'))
  } finally {
    isSaving.value = false
  }
}
</script>

<template>
  <BaseModal
    :model-value="true"
    :title="isEditing ? $t('codeSourceModal.editCodeSource') : $t('codeSourceModal.assignCodeSource')"
    size="sm"
    :close-label="$t('ui.modal.closeDialog')"
    @close="emit('close')"
  >
    <div v-if="isLoading" class="text-autobot-text-tertiary">{{ $t('codeSourceModal.loadingNodes') }}</div>

    <div v-else class="space-y-4">
      <div>
        <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('codeSourceModal.node') }}</label>
        <select
          v-model="selectedNodeId"
          class="w-full border border-autobot-border-strong rounded-md p-2 bg-autobot-bg-input text-autobot-text-primary"
        >
          <option value="">{{ $t('codeSourceModal.selectANode') }}</option>
          <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
            {{ node.hostname }} ({{ node.ip_address }})
          </option>
        </select>
      </div>

      <div>
        <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('codeSourceModal.repositoryPath') }}</label>
        <input
          v-model="repoPath"
          type="text"
          class="w-full border border-autobot-border-strong rounded-md p-2 text-autobot-text-primary"
        />
      </div>

      <div>
        <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('codeSourceModal.branch') }}</label>
        <input
          v-model="branch"
          type="text"
          class="w-full border border-autobot-border-strong rounded-md p-2 text-autobot-text-primary"
        />
      </div>

      <div v-if="error" class="text-autobot-error text-sm">{{ error }}</div>
    </div>

    <template #actions>
      <button @click="emit('close')" class="btn btn-secondary">
        {{ $t('codeSourceModal.cancel') }}
      </button>
      <button
        @click="handleAssign"
        :disabled="!selectedNodeId || isSaving"
        class="btn btn-primary"
      >
        {{ isSaving ? $t('codeSourceModal.saving') : (isEditing ? $t('codeSourceModal.update') : $t('codeSourceModal.assign')) }}
      </button>
    </template>
  </BaseModal>
</template>
