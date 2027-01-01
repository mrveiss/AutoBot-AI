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
        <p class="mt-1 whitespace-pre-line break-words text-autobot-text-secondary">{{ restore.message }}</p>
      </li>
    </ul>
  </BaseCard>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, BaseSpinner } from '@autobot/ui'
import type { RestoreRecord } from '@/composables/useBackupRecordsApi'
import { formatFleetDateTime } from '@/composables/useTimezone'

const NS = 'backupsView.restores'
const BADGES = { running: 'info', succeeded: 'success', failed: 'error', interrupted: 'warning' } as const

defineProps<{
  restores: RestoreRecord[]
  /** Whether a read has answered at least once; until then there is nothing to call empty. */
  wasRead: boolean
  error: string | null
  nodeName: (nodeId: string) => string
}>()

const emit = defineEmits<{ retry: [] }>()
const { t } = useI18n()
</script>
