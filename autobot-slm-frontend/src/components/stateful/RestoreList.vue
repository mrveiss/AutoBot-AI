<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  RestoreList - the restores that run, and how the ended ones ended (#24387). It only shows them; the
  page reads them.
-->
<template>
  <BaseCard :title="t(`${NS}.title`)" :subtitle="t(`${NS}.subtitle`)" data-testid="restores">
    <!-- Always there, so that a screen reader hears what is put into it -->
    <p role="status" aria-live="polite" class="sr-only" data-testid="restores-announcement">{{ announcement }}</p>
    <BaseAlert v-if="error" variant="error" :title="t(`${NS}.unreadable`)" class="mb-4" data-testid="restores-error">
      <p>{{ error }}</p>
      <BaseButton class="mt-3" variant="secondary" size="sm" @click="emit('retry')">{{ t(`${NS}.retry`) }}</BaseButton>
    </BaseAlert>
    <p v-if="!wasRead && !error" role="status" class="flex items-center gap-2 text-sm text-autobot-text-secondary">
      <BaseSpinner size="sm" />{{ t(`${NS}.loading`) }}
    </p>
    <p v-else-if="wasRead && restores.length === 0" class="text-sm text-autobot-text-tertiary">{{ t(`${NS}.empty`) }}</p>
    <ul v-else class="divide-y divide-autobot-border">
      <li v-for="restore in restores" :key="restore.job_id" class="py-3 text-sm" data-testid="restore">
        <div class="flex flex-wrap items-center gap-2">
          <BaseBadge :variant="BADGES[restore.state]" size="sm">{{ t(`${NS}.state.${restore.state}`) }}</BaseBadge>
          <span class="text-autobot-text-primary">
            {{ t(`${NS}.what`, { backup: restore.backup_id, node: nodeName(restore.node_id) }) }}
          </span>
          <span class="text-autobot-text-tertiary">
            {{ t(`${NS}.started`, { time: formatFleetDateTime(restore.started_at, '-') }) }}
          </span>
          <span v-if="restore.ended_at" class="text-autobot-text-tertiary">
            {{ t(`${NS}.ended`, { time: formatFleetDateTime(restore.ended_at, '-') }) }}
          </span>
        </div>
        <p class="mt-1 whitespace-pre-line break-words text-autobot-text-secondary">{{ words(restore) }}</p>
      </li>
    </ul>
  </BaseCard>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, BaseSpinner } from '@autobot/ui'
import type { RestoreRecord } from '@/composables/useBackupRecordsApi'
import { formatFleetDateTime } from '@/composables/useTimezone'

const NS = 'backupsView.restores'
const BADGES = { running: 'info', succeeded: 'success', failed: 'error', interrupted: 'warning' } as const

const props = defineProps<{
  restores: RestoreRecord[]
  /** Whether a read has answered at least once; until then there is nothing to call empty. */
  wasRead: boolean
  error: string | null
  nodeName: (nodeId: string) => string
}>()

const emit = defineEmits<{ retry: [] }>()
const { t, te } = useI18n()

/** The page's own text for a code it knows; for anything else what the server stored. */
function words(restore: RestoreRecord): string {
  const key = `${NS}.code.${restore.code}`
  return restore.code && te(key) ? t(key) : restore.message
}

const announcement = ref('')
/** The state of each restore at the last read; null until the first one, which announces nothing. */
let known: Map<string, RestoreRecord['state']> | null = null

/** Ended since the last read: it ran then, or it is new and has ended already. */
function hasEnded(restore: RestoreRecord, before: Map<string, RestoreRecord['state']>): boolean {
  return restore.state !== 'running' && (before.get(restore.job_id) ?? 'running') === 'running'
}

watch(
  () => [props.wasRead, props.restores] as const,
  ([wasRead, restores]) => {
    if (!wasRead) return
    const before = known
    known = new Map(restores.map((restore) => [restore.job_id, restore.state]))
    const ended = before ? restores.filter((restore) => hasEnded(restore, before)) : []
    if (ended.length === 0) return
    announcement.value = ended
      .map((restore) =>
        t(`${NS}.announce`, {
          backup: restore.backup_id,
          node: props.nodeName(restore.node_id),
          state: t(`${NS}.state.${restore.state}`),
        }),
      )
      .join(' ')
  },
  { immediate: true },
)
</script>
