<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  FleetCertTable — when the certificate on each fleet node expires (#926), on the kit table (#14778).
  A list that did not load says so; it is not a fleet without certificates.
-->
<template>
  <section class="mb-6">
    <div class="pb-3 flex items-center justify-between">
      <h3 class="font-semibold text-autobot-text-primary">{{ $t('securityView.fleetDeployedCertExpiry') }}</h3>
      <BaseButton variant="secondary" size="sm" :disabled="loading" :aria-label="$t('securityView.refreshFleetCertExpiry')" @click="emit('refresh')">
        {{ loading ? $t('securityView.loading') : $t('securityView.refresh') }}
      </BaseButton>
    </div>
    <BaseAlert v-if="failed" variant="error" class="mb-3" :message="$t('securityView.fleetCertsLoadFailed')" data-testid="fleet-certs-error" />
    <BaseTable
      v-if="certs.length > 0 || !failed"
      :columns="columns"
      :rows="rows"
      row-key="cert_id"
      size="compact"
      :aria-label="$t('securityView.fleetDeployedCertExpiry')"
      :loading="loading && certs.length === 0"
      :loading-label="$t('securityView.loading')"
      data-testid="fleet-certs"
    >
      <template #empty>{{ $t('securityView.noCertRecordsYetRun') }}<code class="text-xs bg-autobot-bg-tertiary px-1 rounded-sm">setup-internal-ca.yml</code>{{ $t('securityView.toIssueCASignedCertsAnd') }}</template>
      <template #cell-subject="{ row }">
        <span class="block max-w-xs truncate" :title="asCert(row).subject ?? undefined">{{ asCert(row).subject || '—' }}</span>
      </template>
      <template #cell-days_until_expiry="{ row }">
        <BaseBadge size="sm" :rounded="false" :variant="expiryVariant(asCert(row).days_until_expiry)">{{ expiryText(asCert(row).days_until_expiry) }}</BaseBadge>
      </template>
      <template #cell-status="{ row }">
        <BaseBadge size="sm" :rounded="false" :variant="statusVariant(asCert(row).status)">{{ asCert(row).status }}</BaseBadge>
      </template>
    </BaseTable>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseTable, type BaseTableColumn, type SemanticVariant, type TableRow } from '@autobot/ui'
import { formatFleetDate } from '@/composables/useTimezone'
import type { FleetCert } from '@/types/api-responses'
import { useExpiryText } from './useExpiryText'

const props = defineProps<{ certs: FleetCert[]; loading: boolean; failed: boolean }>()
const emit = defineEmits<{ refresh: [] }>()

const { t } = useI18n()
const { expiryText } = useExpiryText()

// BaseTable rows are plain records; the API interface carries no index signature.
const rows = computed<TableRow[]>(() => props.certs.map((cert) => ({ ...cert })))
const asCert = (row: TableRow): FleetCert => row as unknown as FleetCert

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'node_id', label: t('securityView.node'), monospace: true },
  { key: 'subject', label: t('securityView.subject') },
  { key: 'not_after', label: t('securityView.expires'), formatter: (value) => (value ? formatFleetDate(String(value)) : '—') },
  { key: 'days_until_expiry', label: t('securityView.daysLeft') },
  { key: 'status', label: t('securityView.status') },
])

function expiryVariant(days: number | null): SemanticVariant {
  if (days === null) return 'neutral'
  if (days <= 14) return 'error'
  return days <= 30 ? 'warning' : 'success'
}

function statusVariant(status: string): SemanticVariant {
  if (status === 'active') return 'success'
  return status === 'expired' ? 'error' : 'neutral'
}
</script>
