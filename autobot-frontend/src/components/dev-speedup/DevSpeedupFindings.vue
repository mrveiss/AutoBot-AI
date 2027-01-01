<script setup lang="ts">
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** One analysis report: its counts, then at most `MAX_ROWS` findings (#20973). Server text is shown as data. */

import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseTable, type BaseTableColumn, type TableRow } from '@autobot/ui'
import type { AnalysisReport, FindingRow } from '@/composables/useDevSpeedupAnalysis'

const MAX_ROWS = 100
const MAX_LOCATIONS = 10

const props = defineProps<{ report: AnalysisReport }>()
const { t } = useI18n()

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'locations', label: t('views.devSpeedup.analysis.location'), wrap: true, monospace: true },
  { key: 'title', label: t('views.devSpeedup.analysis.finding'), wrap: true },
])
const shown = computed(() => props.report.rows.slice(0, MAX_ROWS))
const rows = computed(() => shown.value.map((row, id) => ({ ...row, id })))

/** A count, said as a floor when the server stopped at a limit or did not look at every file. */
function atLeast(count: number, capped: boolean): string {
  return capped || props.report.incomplete ? t('views.devSpeedup.analysis.atLeast', { count }) : String(count)
}

/** The file counts worth saying, by message key. */
const fileNotes = computed(() => {
  const files = props.report.files
  return [
    { key: 'notRead', count: files.not_read },
    { key: 'notIndexed', count: files.failed_to_index },
    { key: 'leftOut', count: files.left_out_large },
    { key: 'removed', count: files.removed },
  ].filter((note) => note.count > 0)
})

/** Places not listed: counted from all that hold the finding, which may be more than the server sends. */
function morePlaces(row: FindingRow): number {
  return (row.places ?? row.locations.length) - Math.min(row.locations.length, MAX_LOCATIONS)
}

/** The table hands a slot its row untyped. */
const finding = (row: TableRow): FindingRow => row as unknown as FindingRow

function heading(row: FindingRow): string {
  if (row.blockLines) return t('views.devSpeedup.analysis.block', { lines: row.blockLines, places: row.places })
  return row.title || t('views.devSpeedup.analysis.unusedImport')
}
</script>

<template>
  <div class="flex flex-col gap-3">
    <div v-if="report.counts.length" class="flex flex-wrap gap-2">
      <BaseBadge v-for="entry in report.counts" :key="entry.name" variant="info">
        {{ entry.name }}: {{ atLeast(entry.count, entry.capped) }}
      </BaseBadge>
    </div>
    <ul v-if="fileNotes.length" class="text-sm file-notes">
      <li v-for="note in fileNotes" :key="note.key">
        {{ $t(`views.devSpeedup.analysis.files.${note.key}`, { count: note.count }) }}
      </li>
    </ul>
    <p v-if="report.incomplete" class="text-sm text-muted">{{ $t('views.devSpeedup.analysis.incompleteNote') }}</p>
    <p v-if="report.capped" class="text-sm text-muted">{{ $t('views.devSpeedup.analysis.cappedNote') }}</p>
    <p v-if="!report.total" class="text-sm">
      {{ report.incomplete ? $t('views.devSpeedup.analysis.nothingFoundPartial') : $t('views.devSpeedup.analysis.nothingFound') }}
    </p>
    <template v-else>
      <p class="text-sm findings-total">
        {{ $t('views.devSpeedup.analysis.total', { count: atLeast(report.total, report.capped) }) }}
      </p>
      <p v-if="shown.length < report.total" class="text-sm text-muted">
        {{ $t('views.devSpeedup.analysis.shown', { shown: shown.length, total: atLeast(report.total, report.capped) }) }}
      </p>
      <BaseTable :columns="columns" :rows="rows" row-key="id" :aria-label="$t('views.devSpeedup.analysis.title')">
        <template #cell-locations="{ row }">
          <div v-for="location in finding(row).locations.slice(0, MAX_LOCATIONS)" :key="location">{{ location }}</div>
          <div v-if="morePlaces(finding(row)) > 0" class="text-muted">
            {{ $t('views.devSpeedup.analysis.morePlaces', { count: morePlaces(finding(row)) }) }}
          </div>
        </template>
        <template #cell-title="{ row }">
          <strong>{{ heading(finding(row)) }}</strong>
          <div v-if="finding(row).note" class="text-muted">{{ finding(row).note }}</div>
          <pre v-if="finding(row).excerpt" class="whitespace-pre-wrap font-mono text-xs">{{ finding(row).excerpt }}</pre>
          <div v-else-if="finding(row).blockLines" class="text-muted">{{ $t('views.devSpeedup.analysis.noPreview') }}</div>
        </template>
      </BaseTable>
    </template>
  </div>
</template>
