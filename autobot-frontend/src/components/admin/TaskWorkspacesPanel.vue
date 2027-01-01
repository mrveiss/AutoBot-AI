<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  Task workspaces (#20976): lists the per-task containers with their limits and removes one
  after a confirmation. Nothing is removed without that confirmation. The server decides who
  may list or remove (administrator); a refusal is shown as a refusal.
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCard, BaseTable, isHttpError, type BaseTableColumn } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { getApiBase } from '@/config/ssot-config'
import { createLogger } from '@/utils/debugUtils'
import { formatDateTime, formatFileSize, formatUptime } from '@/utils/formatHelpers'
import type { components } from '@/types/generated/api'

type Workspace = components['schemas']['WorkspaceInfoResponse']

// GET /stats is typed `dict` on the server, so api.ts has no schema for the envelope.
interface WorkspaceStats {
  active_count: number
  max_workspaces: number
  idle_expiry_seconds: number
  disk_quota_mb: number
  disk_quota_enabled: boolean
  workspaces: Workspace[]
}

const { t } = useI18n()
const { confirm } = useConfirmDialog()
const logger = createLogger('TaskWorkspacesPanel')

// A URL helper, so the unconnected-code gate counts the DELETE below by its method:
// GET on the same path has no caller and stays recorded as such.
const tasksUrl = (): string => `${getApiBase()}/workspace/tasks`

const stats = ref<WorkspaceStats | null>(null)
const loading = ref(true)
const loadFailure = ref<'refused' | 'failed' | null>(null)
const removing = ref<string | null>(null)
const removeFailed = ref<string | null>(null)

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'id', label: t('admin.sandbox.workspaces.colTask'), monospace: true },
  { key: 'image', label: t('admin.sandbox.workspaces.colImage') },
  { key: 'created', label: t('admin.sandbox.workspaces.colCreated') },
  { key: 'active', label: t('admin.sandbox.workspaces.colActive') },
  { key: 'snapshots', label: t('admin.sandbox.workspaces.colSnapshots'), wrap: true },
])

// The server sends seconds since the epoch.
const when = (seconds: number): string => formatDateTime(new Date(seconds * 1000))

const rows = computed(() =>
  (stats.value?.workspaces ?? []).map((w) => ({
    id: w.task_id,
    image: w.image,
    created: when(w.created_at),
    active: when(w.last_active),
    snapshots: w.checkpoint_tags.join(', '),
  })),
)

const limits = computed<string[]>(() => {
  const s = stats.value
  if (!s) return []
  const size = formatFileSize(s.disk_quota_mb * 1024 * 1024)
  return [
    t('admin.sandbox.workspaces.count', { count: s.active_count, max: s.max_workspaces }),
    t('admin.sandbox.workspaces.idle', { duration: formatUptime(s.idle_expiry_seconds) }),
    s.disk_quota_enabled
      ? t('admin.sandbox.workspaces.diskOn', { size })
      : t('admin.sandbox.workspaces.diskOff'),
  ]
})

async function load(): Promise<void> {
  loading.value = true
  loadFailure.value = null
  try {
    stats.value = await apiClient.get<WorkspaceStats>('/api/workspace/stats')
  } catch (err) {
    stats.value = null
    loadFailure.value = isHttpError(err) && [401, 403].includes(err.status) ? 'refused' : 'failed'
    logger.error('Could not load the task workspaces', err)
  } finally {
    loading.value = false
  }
}

async function remove(taskId: string): Promise<void> {
  const confirmed = await confirm({
    title: t('admin.sandbox.workspaces.confirmTitle', { task: taskId }),
    message: t('admin.sandbox.workspaces.confirmBody', { task: taskId }),
  })
  if (!confirmed) return
  removing.value = taskId
  removeFailed.value = null
  try {
    await apiClient.delete(`${tasksUrl()}/${encodeURIComponent(taskId)}`)
    await load()
  } catch (err) {
    removeFailed.value = taskId
    logger.error('Could not remove a task workspace', taskId, err)
  } finally {
    removing.value = null
  }
}

onMounted(load)
</script>

<template>
  <BaseCard
    :title="t('admin.sandbox.workspaces.title')"
    :subtitle="t('admin.sandbox.workspaces.intro')"
    data-testid="task-workspaces"
  >
    <BaseAlert
      v-if="loadFailure === 'refused'"
      variant="warning"
      :message="t('admin.sandbox.workspaces.refused')"
    />
    <BaseAlert
      v-else-if="loadFailure === 'failed'"
      variant="error"
      :message="t('admin.sandbox.workspaces.failed')"
    >
      <template #actions>
        <BaseButton size="sm" variant="secondary" @click="load">{{ t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>

    <div v-else class="space-y-3">
      <p v-for="line in limits" :key="line" class="text-sm text-autobot-text-secondary m-0">{{ line }}</p>
      <BaseAlert
        v-if="removeFailed"
        variant="error"
        :message="t('admin.sandbox.workspaces.removeFailed', { task: removeFailed })"
      />
      <BaseTable
        :columns="columns"
        :rows="rows"
        :loading="loading"
        :loading-label="t('admin.sandbox.workspaces.loading')"
        :aria-label="t('admin.sandbox.workspaces.title')"
        :empty-title="t('admin.sandbox.workspaces.emptyTitle')"
        :empty-description="t('admin.sandbox.workspaces.emptyBody')"
        :actions-label="t('common.actions')"
      >
        <template #actions="{ row }">
          <BaseButton size="sm" variant="error" :disabled="removing !== null" @click="remove(String(row.id))">
            {{ t('admin.sandbox.workspaces.remove') }}
          </BaseButton>
        </template>
      </BaseTable>
    </div>
  </BaseCard>
</template>
