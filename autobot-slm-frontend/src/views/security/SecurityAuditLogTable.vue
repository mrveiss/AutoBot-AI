<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  SecurityAuditLogTable — one page of the audit log on the kit table (#14778). The page owns the filter and
  the paging; its pager goes into the `footer` slot.
-->
<template>
  <BaseTable
    :columns="columns"
    :rows="rows"
    row-key="log_id"
    :aria-label="$t('securityView.auditLogs')"
    :empty-title="$t('securityView.noAuditLogsFound')"
    data-testid="audit-logs"
  >
    <template #cell-category="{ value }"><BaseBadge size="sm">{{ value }}</BaseBadge></template>
    <template #cell-success="{ value }">
      <BaseBadge size="sm" :variant="value ? 'success' : 'error'">{{ value ? $t('securityView.success') : $t('securityView.failed') }}</BaseBadge>
    </template>
    <template v-if="$slots.footer" #footer><slot name="footer" /></template>
  </BaseTable>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseTable, type BaseTableColumn, type TableRow } from '@autobot/ui'
import type { AuditLogResponse } from '@/types/slm'
import { formatCompactRelativeTime } from '@/utils/dateUtils'

const props = defineProps<{ logs: AuditLogResponse[] }>()

const { t } = useI18n()

// BaseTable takes plain records, so each row is a copy of its log entry.
const rows = computed<TableRow[]>(() => props.logs.map((log) => ({ ...log })))
const orDash = (value: unknown): string => (value ? String(value) : '-')

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'timestamp', label: t('securityView.time'), formatter: (value) => formatCompactRelativeTime(String(value)) },
  { key: 'username', label: t('securityView.user'), formatter: orDash },
  { key: 'category', label: t('securityView.category') },
  { key: 'action', label: t('securityView.action') },
  { key: 'resource_type', label: t('securityView.resource'), formatter: orDash },
  { key: 'success', label: t('securityView.status') },
])
</script>
