<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  TlsCertificateTable — the uploaded TLS certificates and what can be done with each (#725), on the
  kit table (#14778). The page owns the requests; this only asks for them.
-->
<template>
  <BaseTable
    :columns="columns"
    :rows="rows"
    row-key="credential_id"
    :aria-label="$t('securityView.tLSCertificates')"
    :actions-label="$t('securityView.actions')"
    :empty-title="$t('securityView.noTLSCertificatesFoundClickUpload')"
    data-testid="tls-certificates"
  >
    <template #cell-hostname="{ row }">
      <div class="font-medium">{{ asEndpoint(row).hostname }}</div>
      <div class="text-xs text-autobot-text-tertiary">{{ asEndpoint(row).ip_address }}</div>
    </template>
    <template #cell-days_until_expiry="{ row }">
      <BaseBadge size="sm" :rounded="false" :variant="expiryVariant(asEndpoint(row).days_until_expiry)">{{ expiryText(asEndpoint(row).days_until_expiry) }}</BaseBadge>
    </template>
    <template #cell-is_active="{ row }">
      <BaseBadge size="sm" :variant="asEndpoint(row).is_active ? 'success' : 'neutral'">{{ asEndpoint(row).is_active ? $t('securityView.active') : $t('securityView.inactive') }}</BaseBadge>
    </template>
    <template #actions="{ row }">
      <div class="flex gap-2 justify-end">
        <BaseButton
          variant="secondary"
          size="sm"
          :loading="renewingId === asEndpoint(row).credential_id"
          :aria-label="$t('securityView.renewCertificateFor', { hostname: asEndpoint(row).hostname })"
          @click="emit('renew', asEndpoint(row).credential_id)"
        >{{ $t('securityView.renew') }}</BaseButton>
        <BaseButton
          variant="secondary"
          size="sm"
          :loading="rotatingId === asEndpoint(row).credential_id"
          :aria-label="$t('securityView.rotateCertificateFor', { hostname: asEndpoint(row).hostname })"
          @click="emit('rotate', asEndpoint(row).credential_id)"
        >{{ $t('securityView.rotate') }}</BaseButton>
        <BaseButton
          variant="secondary"
          size="sm"
          :aria-label="$t(asEndpoint(row).is_active ? 'securityView.disableCertificateFor' : 'securityView.enableCertificateFor', { hostname: asEndpoint(row).hostname })"
          @click="emit('toggle', asEndpoint(row).credential_id, asEndpoint(row).is_active)"
        >{{ asEndpoint(row).is_active ? $t('securityView.disable') : $t('securityView.enable') }}</BaseButton>
        <BaseButton
          variant="error"
          size="sm"
          :aria-label="$t('securityView.deleteCertificateFor', { hostname: asEndpoint(row).hostname })"
          @click="emit('remove', asEndpoint(row).credential_id)"
        >{{ $t('securityView.delete') }}</BaseButton>
      </div>
    </template>
  </BaseTable>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseButton, BaseTable, type BaseTableColumn, type SemanticVariant, type TableRow } from '@autobot/ui'
import type { TLSEndpointResponse } from '@/types/api-responses'
import { useExpiryText } from './useExpiryText'

const props = defineProps<{ endpoints: TLSEndpointResponse[]; renewingId: string | null; rotatingId: string | null }>()
const emit = defineEmits<{
  renew: [credentialId: string]
  rotate: [credentialId: string]
  toggle: [credentialId: string, isActive: boolean]
  remove: [credentialId: string]
}>()

const { t } = useI18n()
const { expiryText } = useExpiryText()

// BaseTable rows are plain records; the API type carries no index signature.
const rows = computed<TableRow[]>(() => props.endpoints.map((endpoint) => ({ ...endpoint })))
const asEndpoint = (row: TableRow): TLSEndpointResponse => row as unknown as TLSEndpointResponse
const orDash = (value: unknown): string => (value ? String(value) : '-')

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'hostname', label: t('securityView.node') },
  { key: 'name', label: t('securityView.name'), formatter: orDash },
  { key: 'common_name', label: t('securityView.commonName'), monospace: true, formatter: orDash },
  { key: 'days_until_expiry', label: t('securityView.expiry') },
  { key: 'is_active', label: t('securityView.status') },
])

// `days_until_expiry` is nullable AND optional in the contract — accept both absent and null.
function expiryVariant(days: number | null | undefined): SemanticVariant {
  if (days == null) return 'neutral'
  if (days <= 7) return 'error'
  if (days <= 30) return 'warning'
  return days <= 90 ? 'info' : 'success'
}
</script>
