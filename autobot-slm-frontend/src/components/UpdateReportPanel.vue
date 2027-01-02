<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  What an update left undone (#23756): the report of the SLM server's own run, and the warnings of the runs Update
  All made on other nodes. A report that is not this update's is never shown as its result.
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert } from '@autobot/ui'
import type { UpdateAllJob } from '@/composables/useCodeSync'
import { formatFleetDateTime } from '@/composables/useTimezone'
import slmApiClient from '@/utils/ApiClient'
import { jobEnded, outcomeOf, viewOfReport, type UpdateReport } from '@/utils/updateReport'

// The report is asked for again and again: a run started elsewhere ends without this page being told.
const POLL_MS = 30000

const props = defineProps<{ job: UpdateAllJob | null }>()
const { t } = useI18n()
const report = ref<UpdateReport | null>(null)
const readFailed = ref(false)

const view = computed(() => viewOfReport(props.job, report.value, readFailed.value))
const shown = computed(() => {
  const current = view.value
  return current.kind === 'result' || current.kind === 'lastRun' ? current.report : null
})
// One list for one update. A last run shown beside an ended job is another update, so each keeps its own list.
const warningLists = computed(() => {
  const ofStages = jobEnded(props.job) ? (props.job?.stages ?? []).flatMap((stage) => stage.warnings ?? []) : []
  const ofReport = shown.value?.warnings ?? []
  const apart = view.value.kind === 'lastRun' && jobEnded(props.job)
  const lists = apart
    ? [
        { label: 'warnings', items: ofReport },
        { label: 'jobWarnings', items: ofStages },
      ]
    : [{ label: 'warnings', items: [...ofStages, ...ofReport] }]
  return lists.filter((list) => list.items.length > 0)
})
const warnings = computed(() => warningLists.value.flatMap((list) => list.items))
const visible = computed(() => view.value.kind !== 'none' || warnings.value.length > 0)
const clean = computed(
  () => view.value.kind === 'result' && !!shown.value && outcomeOf(shown.value) === 'succeeded' && !warnings.value.length,
)

// Each start takes a new generation; a request or timer from an older one does nothing when it returns.
let generation = 0
let timer: ReturnType<typeof setTimeout> | null = null

async function poll(mine: number): Promise<void> {
  try {
    const data: UpdateReport = await slmApiClient.get('/code-sync/update-all/report')
    if (mine === generation) {
      report.value = data
      readFailed.value = false
    }
  } catch {
    // The SLM is restarting, or this user may not read it: say it could not be read, and ask again.
    if (mine === generation) readFailed.value = true
  }
  if (mine === generation) timer = setTimeout(() => void poll(mine), POLL_MS)
}

function stop(): void {
  generation += 1
  if (timer) clearTimeout(timer)
  timer = null
}

// A job that starts or ends makes what was read before it out of date.
watch(
  () => `${props.job?.job_id}:${props.job?.status}`,
  () => {
    stop()
    report.value = null
    readFailed.value = false
    void poll(generation)
  },
  { immediate: true },
)
onBeforeUnmount(stop)
</script>

<template>
  <BaseAlert v-if="visible" :variant="clean ? 'info' : 'warning'" data-testid="update-report">
    <template #title>{{ t('updateReportPanel.title') }}</template>
    <p v-if="view.kind === 'unreadable'">{{ t('updateReportPanel.unreadable') }}</p>
    <p v-else-if="view.kind === 'noOwnRun'">{{ t('updateReportPanel.noOwnRun') }}</p>
    <p v-else-if="view.kind === 'unattributed'">{{ t('updateReportPanel.unattributed') }}</p>
    <p v-else-if="view.kind === 'otherRun'">
      {{ t('updateReportPanel.otherRun', { time: formatFleetDateTime(view.startedAt) }) }}
    </p>
    <template v-if="shown">
      <p v-if="view.kind === 'lastRun' && shown.run_started_at">
        {{ t('updateReportPanel.lastRun', { time: formatFleetDateTime(shown.run_started_at) }) }}
      </p>
      <p data-testid="update-report-outcome">
        {{
          t(`updateReportPanel.${outcomeOf(shown)}`, {
            failed: shown.failed_hosts,
            unreachable: shown.unreachable_hosts,
          })
        }}
      </p>
      <p v-if="shown.failed_task">{{ t('updateReportPanel.failedTask', { task: shown.failed_task }) }}</p>
      <pre v-if="shown.error" class="whitespace-pre-wrap break-words text-xs">{{ shown.error }}</pre>
    </template>
    <template v-for="list in warningLists" :key="list.label">
      <p class="mt-2">{{ t(`updateReportPanel.${list.label}`) }}</p>
      <ul class="list-disc pl-5" :data-testid="`update-report-${list.label}`">
        <li v-for="(warning, index) in list.items" :key="index" class="break-words" data-testid="update-report-warning">
          {{ warning }}
        </li>
      </ul>
    </template>
  </BaseAlert>
</template>
