<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The edit, archive, restore and delete buttons of one project card (GH#11129 P2). Archiving, restoring and
  deleting need a company owner or admin (#15765): the server decides, this only says so beforehand.
-->
<template>
  <div class="card-lifecycle-actions">
    <!-- #17681: PATCH /api/llc/projects/{id} has always worked and nothing called it, so projects were
         write-once at creation. Not gated on lifecycle_state or role: renaming is not a lifecycle
         operation, and an archived project with a wrong name is exactly the one you need to fix. -->
    <BaseButton variant="secondary" size="sm" @click="emit('edit')">
      {{ t('llcBrowser.projects.edit') }}
    </BaseButton>
    <BaseButton
      v-if="active"
      variant="secondary"
      size="sm"
      data-testid="project-archive"
      :loading="busy === 'archive'"
      :disabled="blocked || busy === 'archive'"
      :aria-describedby="blocked ? reasonId : undefined"
      @click="archiveProject"
    >
      {{ t('llcBrowser.projects.archive') }}
    </BaseButton>
    <!-- #17683: the archive-before-delete rule was expressed only by the Delete button's absence, which
         reads as a broken page rather than as a precondition. -->
    <span v-if="active" class="field-label-hint">{{ t('llcBrowser.projects.archiveToDeleteHint') }}</span>
    <template v-if="project.lifecycle_state === 'archived' || project.lifecycle_state === 'pending_disposal'">
      <BaseButton
        variant="secondary"
        size="sm"
        data-testid="project-restore"
        :loading="busy === 'restore'"
        :disabled="blocked || busy === 'restore'"
        :aria-describedby="blocked ? reasonId : undefined"
        @click="restoreProject"
      >
        {{ t('llcBrowser.projects.restore') }}
      </BaseButton>
      <BaseButton
        variant="secondary"
        size="sm"
        data-testid="project-delete"
        :loading="busy === 'delete'"
        :disabled="blocked || busy === 'delete'"
        :aria-describedby="blocked ? reasonId : undefined"
        @click="deleteProject"
      >
        {{ t('llcBrowser.projects.delete') }}
      </BaseButton>
    </template>
    <span v-if="blocked" :id="reasonId" class="field-label-hint" data-testid="project-lifecycle-reason">
      {{ t('llcBrowser.projects.ownerAdminOnly') }}
    </span>
    <BaseAlert v-if="error" variant="error" :message="error" class="mb-3" dismissible :dismiss-label="t('common.dismiss')" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { BaseAlert, BaseButton } from '@autobot/ui'

const props = defineProps<{
  project: { id: string; lifecycle_state?: string | null }
  /** The server's verdict on owner/admin writes; means nothing until `standingKnown`. */
  canManage: boolean
  standingKnown: boolean
}>()
const emit = defineEmits<{ edit: []; changed: [] }>()

const logger = createLogger('ProjectLifecycleActions')
const api = useApiClient()
const { t } = useI18n()

const busy = ref<'archive' | 'restore' | 'delete' | null>(null)
const error = ref('')

const active = computed(() => props.project.lifecycle_state === 'active' || !props.project.lifecycle_state)
// While the role is unknown nothing is claimed about it: the buttons work and the server decides.
const blocked = computed(() => props.standingKnown && !props.canManage)
const reasonId = computed(() => `project-lifecycle-reason-${props.project.id}`)

/** POST one lifecycle action; a refusal or a failure is told in this page's own words. */
async function run(action: 'archive' | 'restore' | 'delete', send: () => Promise<unknown>, say: (status?: number) => string) {
  busy.value = action
  error.value = ''
  try {
    await send()
    emit('changed')
  } catch (err) {
    logger.error(`Failed to ${action} project`, err)
    error.value = say((err as { status?: number })?.status)
  } finally {
    busy.value = null
  }
}

function archiveProject(): Promise<void> {
  const send = () => api.post(`/api/llc/projects/${props.project.id}/archive`)
  return run('archive', send, (status) =>
    status === 403 ? t('llcBrowser.projects.ownerAdminOnly') : t('llcBrowser.projects.archiveError'),
  )
}

function restoreProject(): Promise<void> {
  const send = () => api.post(`/api/llc/projects/${props.project.id}/restore`)
  return run('restore', send, (status) =>
    status === 403 ? t('llcBrowser.projects.ownerAdminOnly') : t('llcBrowser.projects.restoreError'),
  )
}

async function deleteProject(): Promise<void> {
  if (!window.confirm(t('llcBrowser.projects.confirmDelete'))) return
  // #17683: a non-archived project is refused with a 409; that, a permission refusal and a network fault
  // read differently. The backend's own text is not translated, so it is not shown.
  const send = () => api.post(`/api/llc/projects/${props.project.id}/dispose`)
  await run('delete', send, (status) => {
    if (status === 409) return t('llcBrowser.projects.deleteNeedsArchive')
    if (status === 403) return t('llcBrowser.projects.deleteForbidden')
    return t('llcBrowser.projects.deleteError')
  })
}
</script>
