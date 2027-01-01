<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  CreateBackupDialog - which node and which service to back up. For the secrets store only the nodes that
  have it are offered (#24267). The page starts the backup and closes the dialog.
-->
<template>
  <BaseModal
    v-model="open"
    :close-on-esc="!busy"
    :title="$t('backupsView.createBackup')"
    size="sm"
    :close-label="$t('ui.modal.closeDialog')"
  >
    <div class="space-y-4">
      <div>
        <label for="create-backup-node" class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('backupsView.node') }}</label>
        <select
          id="create-backup-node"
          v-model="form.node_id"
          class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
        >
          <option value="">{{ $t('backupsView.selectANode') }}</option>
          <option v-for="node in offered" :key="node.node_id" :value="node.node_id">
            {{ node.hostname }} ({{ node.ip_address }})
          </option>
        </select>
      </div>

      <div>
        <label for="create-backup-service" class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('backupsView.serviceType') }}</label>
        <select
          id="create-backup-service"
          v-model="form.service_type"
          class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
        >
          <option v-for="svc in SERVICE_TYPES" :key="svc" :value="svc">{{ svc }}</option>
        </select>
      </div>

      <BaseAlert v-if="fleetStore.nodesError" variant="error" :title="$t('backupsView.nodesUnreadable')">
        <p>{{ fleetStore.nodesError }}</p>
        <BaseButton class="mt-3" variant="secondary" size="sm" @click="loadNodes">{{ $t('backupsView.retry') }}</BaseButton>
      </BaseAlert>
      <p v-if="waiting" role="status" class="flex items-center gap-2 text-sm text-autobot-text-secondary">
        <BaseSpinner size="sm" />{{ $t('backupsView.nodesLoading') }}
      </p>

      <BaseAlert v-if="isSecrets && rulesError" variant="error" :title="$t('backupsView.rulesUnreadable')">
        <p>{{ rulesError }}</p>
        <BaseButton class="mt-3" variant="secondary" size="sm" @click="loadRules">{{ $t('backupsView.retry') }}</BaseButton>
      </BaseAlert>
      <BaseAlert v-else-if="isSecrets && rules && !waiting && !fleetStore.nodesError && offered.length === 0" variant="warning" :message="$t('backupsView.noBackendNode')" />
    </div>
    <template #actions>
      <button
        @click="open = false"
        class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-tertiary rounded-md hover:bg-autobot-bg-active"
      >
        {{ $t('backupsView.cancel') }}
      </button>
      <button
        @click="submit"
        :disabled="!chosen || busy"
        data-testid="create-backup-submit"
        class="px-4 py-2 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-md hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
      >
        <div v-if="busy" class="animate-spin w-4 h-4 border-2 border-white border-t-transparent rounded-full"></div>
        {{ $t('backupsView.createBackup') }}
      </button>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseModal, BaseSpinner, httpErrorText } from '@autobot/ui'
import { useBackupRecordsApi, type SecretsBackupRules } from '@/composables/useBackupRecordsApi'
import { useFleetStore } from '@/stores/fleet'
import type { BackupRequest } from '@/types/slm'

const SERVICE_TYPES = ['redis', 'chromadb', 'sqlite', 'secrets']

const open = defineModel<boolean>({ required: true })
defineProps<{ busy: boolean }>()
const emit = defineEmits<{ create: [request: BackupRequest] }>()

const { t } = useI18n()
const fleetStore = useFleetStore()
const { getSecretsBackupRules } = useBackupRecordsApi()

const form = ref({ node_id: '', service_type: 'redis' })
const rules = ref<SecretsBackupRules | null>(null)
const rulesError = ref('')
const isSecrets = computed(() => form.value.service_type === 'secrets')
/** For the secrets store, no node is offered until the server has said which roles have one. */
const offered = computed(() => {
  if (!isSecrets.value) return fleetStore.nodeList
  const roles: readonly string[] = rules.value?.node_roles ?? []
  return fleetStore.nodeList.filter((node) => node.roles.some((role) => roles.includes(role)))
})
const chosen = computed(() => offered.value.some((node) => node.node_id === form.value.node_id))

/** Nodes, or for the secrets store the roles that have it, are still on their way. */
const waiting = computed(() => fleetStore.isLoading || (isSecrets.value && !rules.value && !rulesError.value))

function loadNodes(): void {
  // The store keeps the reason in `nodesError`, which the dialog shows.
  fleetStore.fetchNodes().catch(() => {})
}

async function loadRules(): Promise<void> {
  rulesError.value = ''
  try {
    rules.value = await getSecretsBackupRules()
  } catch (err) {
    rulesError.value = httpErrorText(err, t('common.errors.unknown'))
  }
}

watch(open, (shown) => {
  if (shown) {
    form.value = { node_id: '', service_type: 'redis' }
    void loadRules()
  }
})

function submit(): void {
  if (chosen.value) emit('create', { ...form.value })
}
</script>
