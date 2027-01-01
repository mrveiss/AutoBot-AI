<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  KnowledgeBackupCard - whether the daily knowledge backup runs, how the last one ended and when the
  next one is due (#22665). It only reports: the backend decides the hour and does the backup.
-->
<template>
  <BaseCard :title="t(`${NS}.title`)" :subtitle="t(`${NS}.subtitle`)" data-testid="knowledge-backup">
    <BaseAlert v-if="error" variant="error" :title="t(`${NS}.unreadable`)" data-testid="knowledge-backup-error">
      <p>{{ error }}</p>
      <BaseButton class="mt-3" variant="secondary" size="sm" @click="load">{{ t(`${NS}.retry`) }}</BaseButton>
    </BaseAlert>
    <p v-else-if="!backup" role="status" class="flex items-center gap-2 text-sm text-autobot-text-secondary">
      <BaseSpinner size="sm" />{{ t(`${NS}.loading`) }}
    </p>
    <template v-else>
      <BaseAlert v-if="problem" class="mb-4" variant="warning" data-testid="knowledge-backup-problem">
        <p>{{ problem }}</p>
        <!-- #24267: "not started" is also what a backend that is still starting up answers, so ask again -->
        <BaseButton v-if="schedule === 'notStarted'" class="mt-3" variant="secondary" size="sm" :loading="loading" @click="load">
          {{ t(`${NS}.retry`) }}
        </BaseButton>
      </BaseAlert>
      <dl class="grid gap-4 sm:grid-cols-3 text-sm">
        <div>
          <dt class="text-autobot-text-tertiary">{{ t(`${NS}.schedule`) }}</dt>
          <dd class="mt-1"><BaseBadge :variant="isRunning ? 'success' : 'error'" size="sm">{{ t(`${NS}.${schedule}`) }}</BaseBadge></dd>
        </div>
        <div>
          <dt class="text-autobot-text-tertiary">{{ t(`${NS}.lastRun`) }}</dt>
          <dd class="mt-1 flex flex-wrap items-center gap-2 text-autobot-text-primary">
            {{ formatFleetDateTime(backup.last_backup_at, t(`${NS}.noRunYet`)) }}
            <BaseBadge v-if="backup.last_backup_result" :variant="hasFailed ? 'error' : 'success'" size="sm">{{ t(`${NS}.${hasFailed ? 'failed' : 'succeeded'}`) }}</BaseBadge>
          </dd>
        </div>
        <div v-if="isRunning">
          <dt class="text-autobot-text-tertiary">{{ t(`${NS}.nextRun`) }}</dt>
          <dd class="mt-1 text-autobot-text-primary">{{ formatFleetDateTime(backup.next_run_at, '—') }}</dd>
        </div>
      </dl>
    </template>
  </BaseCard>
</template>

<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, BaseSpinner } from '@autobot/ui'
import { useKnowledgeBackupStatus } from '@/composables/useKnowledgeBackupStatus'
import { formatFleetDateTime } from '@/composables/useTimezone'

const NS = 'backupsView.knowledge'
const { t } = useI18n()
const { backup, loading, error, load } = useKnowledgeBackupStatus()

const isRunning = computed(() => backup.value?.status === 'running')
/** Not started is no stop: the backend answers it too while it is still starting up. */
const schedule = computed(() => {
  if (backup.value?.status === 'unavailable') return 'notStarted'
  return isRunning.value ? 'running' : 'stopped'
})
/** Anything but a success is a failure: an answer nobody knows must not look like a good backup. */
const hasFailed = computed(() => {
  const result = backup.value?.last_backup_result
  return !!result && result.status !== 'success'
})

/** What an administrator has to act on, in words. */
const problem = computed(() => {
  if (schedule.value === 'notStarted') return t(`${NS}.notStartedHint`)
  if (!isRunning.value) return t(`${NS}.stoppedHint`)
  return hasFailed.value ? t(`${NS}.failedHint`) : ''
})

onMounted(load)
</script>
