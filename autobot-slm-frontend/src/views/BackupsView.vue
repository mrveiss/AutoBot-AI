<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * Backups View
 *
 * Manages backups for stateful services (Phase 4 - Issue #726).
 *
 * Issue #15225: the replications tab was removed from here — replication
 * management is consolidated into the Orchestration "replication" tab,
 * which mounts the full ReplicationView.vue surface (list, create, start,
 * stop, verify-sync, promote). /backups/replications now redirects there.
 */

import { ref, computed, onMounted } from 'vue'
import { useSlmApi } from '@/composables/useSlmApi'
import KnowledgeBackupCard from '@/components/KnowledgeBackupCard.vue'
import { useAuthStore } from '@/stores/auth'
import { useFleetStore } from '@/stores/fleet'
import { formatFleetDateTime } from '@/composables/useTimezone'
import { errorText } from '@/utils/errorText'
import { useI18n } from 'vue-i18n'
import type { Backup, BackupRequest } from '@/types/slm'
import { BaseModal, formatBytes, useToast } from '@autobot/ui'
const { showToast } = useToast()
// #13307: confirm/error strings go through i18n like the rest of the view;
// they were the only hardcoded English left in this file.
const { t } = useI18n()

const api = useSlmApi()
const authStore = useAuthStore()
const fleetStore = useFleetStore()

// Backups state
const backups = ref<Backup[]>([])
const isLoadingBackups = ref(false)
const showCreateBackupDialog = ref(false)
const newBackup = ref<BackupRequest>({
  node_id: '',
  service_type: 'redis',
})
const isCreatingBackup = ref(false)

// Node list for dropdowns
const nodeOptions = computed(() =>
  fleetStore.nodeList.map((node) => ({
    value: node.node_id,
    label: `${node.hostname} (${node.ip_address})`,
  }))
)

// Service types
const serviceTypes = ['redis', 'chromadb', 'sqlite', 'secrets']

onMounted(async () => {
  await Promise.all([fetchBackups(), fleetStore.fetchNodes().catch(() => {})]) // the shell tells a failed node list
})

// =============================================================================
// Backups
// =============================================================================

async function fetchBackups(): Promise<void> {
  isLoadingBackups.value = true
  try {
    backups.value = await api.getBackups()
  } finally {
    isLoadingBackups.value = false
  }
}

async function handleCreateBackup(): Promise<void> {
  if (!newBackup.value.node_id) return

  isCreatingBackup.value = true
  try {
    await api.createBackup(newBackup.value)
    showCreateBackupDialog.value = false
    newBackup.value = { node_id: '', service_type: 'redis' }
    await fetchBackups()
  } catch (e) {
    showToast(`${t('backupsView.createFailed')}: ${errorText(e)}`, 'error')
  } finally {
    isCreatingBackup.value = false
  }
}

async function handleRestore(backupId: string): Promise<void> {
  if (!confirm(t('backupsView.confirmRestore'))) {
    return
  }

  try {
    await api.restoreBackup(backupId)
    await fetchBackups()
  } catch (e) {
    showToast(`${t('backupsView.restoreFailed')}: ${errorText(e)}`, 'error')
  }
}

// #13307: deletion is irreversible and removes the stored file, so it is
// confirmed. Retention prunes automatically after a successful backup; this is
// the manual path for reclaiming space now rather than on the next run.
async function handleDeleteBackup(backupId: string): Promise<void> {
  if (!confirm(t('backupsView.confirmDelete'))) {
    return
  }

  try {
    await api.deleteBackup(backupId)
    await fetchBackups()
  } catch (e) {
    showToast(`${t('backupsView.deleteFailed')}: ${errorText(e)}`, 'error')
  }
}

// =============================================================================
// Utilities
// =============================================================================

function getBackupStatusClass(state: string): string {
  switch (state) {
    case 'completed':
      return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
    case 'in_progress':
      return 'bg-autobot-pill-info-bg text-autobot-pill-info-fg'
    case 'pending':
      return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    case 'failed':
      return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    default:
      return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
  }
}

function getNodeHostname(nodeId: string): string {
  const node = fleetStore.getNode(nodeId)
  return node?.hostname || nodeId
}
</script>

<template>
  <div class="p-6">
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('backupsView.statefulServices') }}</h1>
        <p class="text-sm text-autobot-text-tertiary mt-1">
          {{ $t('backupsView.manageBackups') }}
        </p>
      </div>
    </div>

    <!-- #22665: the main backend's own daily backup; its route takes administrators only -->
    <KnowledgeBackupCard v-if="authStore.isAdmin" class="mb-6" />

    <!-- Backups Header -->
    <div class="flex items-center justify-between mb-4">
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('backupsView.backupHistory') }}</h2>
      <button
        @click="showCreateBackupDialog = true"
        class="btn btn-primary flex items-center gap-2"
      >
        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
        </svg>
        {{ $t('backupsView.createBackup') }}
      </button>
    </div>

    <!-- Backups Table -->
    <div class="card overflow-hidden">
      <table class="min-w-full divide-y divide-autobot-border">
        <thead class="bg-autobot-bg-secondary">
          <tr>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.backupID') }}</th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.node') }}</th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.service') }}</th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.size') }}</th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.location') }}</th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.status') }}</th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.created') }}</th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('backupsView.actions') }}</th>
          </tr>
        </thead>
        <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border">
          <tr v-for="backup in backups" :key="backup.backup_id">
            <td class="px-6 py-4 whitespace-nowrap text-sm font-mono text-autobot-text-primary">
              {{ backup.backup_id }}
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-primary">
              {{ getNodeHostname(backup.node_id) }}
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
              {{ backup.service_type }}
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
              {{ formatBytes(backup.size_bytes, { units: ['B', 'KB', 'MB', 'GB', 'TB'], zeroText: t('common.zeroSize') }) }}
            </td>
            <!-- #13307: backup_path was already in the API response and the
                 page never rendered it, which is the whole of "no idea where
                 they are created". title= carries the full path for a copy. -->
            <td class="px-6 py-4 text-sm text-autobot-text-tertiary max-w-xs">
              <span v-if="backup.backup_path" class="font-mono text-xs break-all" :title="backup.backup_path">
                {{ backup.backup_path }}
              </span>
              <span v-else class="text-autobot-text-tertiary">{{ $t('backupsView.locationPending') }}</span>
            </td>
            <td class="px-6 py-4 whitespace-nowrap">
              <span :class="['px-2 py-1 text-xs font-medium rounded-full', getBackupStatusClass(backup.status)]">
                {{ backup.status }}
              </span>
              <p v-if="backup.error" class="mt-1 max-w-xs whitespace-normal text-xs text-autobot-text-secondary">{{ backup.error }}</p>
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
              {{ formatFleetDateTime(backup.started_at, '-') }}
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-sm space-x-3">
              <button
                v-if="backup.status === 'completed' && backup.restorable"
                @click="handleRestore(backup.backup_id)"
                class="text-autobot-text-link hover:text-(--text-link-hover) font-medium"
              >
                {{ $t('backupsView.restore') }}
              </button>
              <button
                v-if="backup.status !== 'in_progress'"
                @click="handleDeleteBackup(backup.backup_id)"
                class="text-autobot-error hover:underline font-medium"
              >
                {{ $t('backupsView.delete') }}
              </button>
              <span v-if="backup.status === 'in_progress'" class="text-autobot-text-tertiary">-</span>
            </td>
          </tr>
          <tr v-if="backups.length === 0 && !isLoadingBackups">
            <td colspan="8" class="px-6 py-12 text-center text-autobot-text-tertiary">
              {{ $t('backupsView.noBackupsYetClick') }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Backups Loading -->
    <div v-if="isLoadingBackups" class="flex items-center justify-center py-12">
      <div class="animate-spin w-8 h-8 border-4 border-autobot-primary border-t-transparent rounded-full"></div>
    </div>

    <!-- Create Backup Dialog -->
    <BaseModal
      :close-on-esc="!isCreatingBackup"
      v-model="showCreateBackupDialog"
      :title="$t('backupsView.createBackup')"
      size="sm"
      :close-label="$t('ui.modal.closeDialog')"
    >
      <div class="space-y-4">
        <!-- Node Selection -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('backupsView.node') }}</label>
          <select
            v-model="newBackup.node_id"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
          >
            <option value="">{{ $t('backupsView.selectANode') }}</option>
            <option v-for="opt in nodeOptions" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>

        <!-- Service Type Selection -->
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('backupsView.serviceType') }}</label>
          <select
            v-model="newBackup.service_type"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
          >
            <option v-for="svc in serviceTypes" :key="svc" :value="svc">
              {{ svc }}
            </option>
          </select>
        </div>
      </div>
      <template #actions>
        <button
          @click="showCreateBackupDialog = false"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-tertiary rounded-md hover:bg-autobot-bg-active"
        >
          {{ $t('backupsView.cancel') }}
        </button>
        <button
          @click="handleCreateBackup"
          :disabled="!newBackup.node_id || isCreatingBackup"
          class="px-4 py-2 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-md hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
        >
          <div v-if="isCreatingBackup" class="animate-spin w-4 h-4 border-2 border-white border-t-transparent rounded-full"></div>
          {{ $t('backupsView.createBackup') }}
        </button>
      </template>
    </BaseModal>
  </div>
</template>
