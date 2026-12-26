<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ErrorTable — one page of the reported errors on the kit table (#14778). The message is a button that
  opens the error, so it works from the keyboard. The page owns the filters and the paging; its pager
  goes into the `footer` slot.
-->
<template>
  <BaseTable
    :columns="columns"
    :rows="rows"
    row-key="event_id"
    size="compact"
    :aria-label="$t('monitoring.errorMonitor.errorMonitoring')"
    :loading="loading"
    :loading-label="$t('monitoring.errorMonitor.loading')"
    :empty-title="$t('monitoring.errorMonitor.noErrorsFound')"
    data-testid="errors"
  >
    <template #cell-resolved="{ value }">
      <BaseBadge size="sm" :rounded="false" :variant="value ? 'success' : 'error'">{{ value ? $t('monitoring.errorMonitor.resolved2') : $t('monitoring.errorMonitor.active') }}</BaseBadge>
    </template>
    <template #cell-severity="{ value }"><BaseBadge size="sm" :rounded="false" :variant="severityVariant(String(value))">{{ value }}</BaseBadge></template>
    <template #cell-message="{ row }">
      <button type="button" class="block max-w-sm truncate text-start font-medium text-autobot-text-link cursor-pointer hover:underline" :title="asError(row).message" @click="emit('open', asError(row))">{{ asError(row).message }}</button>
    </template>
    <template v-if="$slots.footer" #footer><slot name="footer" /></template>
  </BaseTable>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseTable, type BaseTableColumn, type SemanticVariant, type TableRow } from '@autobot/ui'
import type { RecentError } from '@/types/api-responses'
import { formatCompactRelativeTime } from '@/utils/dateUtils'

const props = defineProps<{ errors: RecentError[]; loading: boolean }>()
const emit = defineEmits<{ open: [error: RecentError] }>()

const { t } = useI18n()

// BaseTable takes plain records, so each row is a copy of its error.
const rows = computed<TableRow[]>(() => props.errors.map((error) => ({ ...error })))
const asError = (row: TableRow): RecentError => row as unknown as RecentError

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'resolved', label: t('monitoring.errorMonitor.status') },
  { key: 'severity', label: t('monitoring.errorMonitor.severity') },
  { key: 'message', label: t('monitoring.errorMonitor.message') },
  { key: 'hostname', label: t('monitoring.errorMonitor.node') },
  { key: 'event_type', label: t('monitoring.errorMonitor.type') },
  { key: 'timestamp', label: t('monitoring.errorMonitor.time'), formatter: (value) => formatCompactRelativeTime(String(value)) },
])

function severityVariant(severity: string): SemanticVariant {
  switch (severity.toLowerCase()) {
    case 'critical': return 'error'
    case 'error':
    case 'warning': return 'warning'
    default: return 'neutral'
  }
}
</script>
