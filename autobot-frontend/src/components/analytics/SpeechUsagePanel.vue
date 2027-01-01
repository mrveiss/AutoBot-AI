<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  What was sent to external speech providers (#24516). A cost nobody knows is said to be unknown, never $0.
-->
<template>
  <BaseCard scrollable variant="elevated">
    <template #header>
      <h4><Icon name="dollar-sign" /> {{ $t('analytics.speechUsage.title') }}</h4>
    </template>
    <p class="speech-note">{{ $t('analytics.speechUsage.note') }}</p>
    <p v-if="failedToLoad" role="alert">{{ $t('analytics.speechUsage.loadFailed') }}</p>
    <template v-else-if="usage?.rows.length">
      <p class="speech-total" data-testid="speech-total">
        {{ $t('analytics.speechUsage.total', { cost: costText(usage) }) }}
      </p>
      <table class="speech-table">
        <thead>
          <tr>
            <th>{{ $t('analytics.speechUsage.direction') }}</th>
            <th>{{ $t('analytics.speechUsage.provider') }}</th>
            <th>{{ $t('analytics.speechUsage.model') }}</th>
            <th>{{ $t('analytics.speechUsage.amount') }}</th>
            <th>{{ $t('analytics.speechUsage.requests') }}</th>
            <th>{{ $t('analytics.speechUsage.failed') }}</th>
            <th>{{ $t('analytics.speechUsage.cost') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in usage.rows" :key="`${row.direction}|${row.provider}|${row.model}`">
            <td>{{ $t(`analytics.speechUsage.directions.${row.direction}`) }}</td>
            <td>{{ row.provider }}</td>
            <td>{{ row.model || $t('analytics.speechUsage.defaultModel') }}</td>
            <td>{{ amountText(row) }}</td>
            <td>{{ formatNumber(row.requests) }}</td>
            <td>{{ formatNumber(row.failed) }}</td>
            <td data-testid="speech-cost">{{ costText(row) }}</td>
          </tr>
        </tbody>
      </table>
    </template>
    <EmptyState v-else-if="usage" icon="chart-bar" :message="$t('analytics.speechUsage.empty')" />
  </BaseCard>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseCard, EmptyState } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { formatNumber } from '@/utils/formatHelpers'
import type { components } from '@/types/generated/api'

type Usage = components['schemas']['SpeechUsageResponse']
type Row = components['schemas']['SpeechUsageRow']

const { t } = useI18n()
const logger = createLogger('SpeechUsagePanel')
const usage = ref<Usage | null>(null)
const failedToLoad = ref(false)

const costText = (item: Pick<Row, 'requests' | 'known_cost_usd' | 'unknown_cost_requests'>): string => {
  const known = `$${item.known_cost_usd.toFixed(4)}`
  if (!item.unknown_cost_requests) return known
  if (item.unknown_cost_requests >= item.requests) return t('analytics.speechUsage.unknown')
  return t('analytics.speechUsage.knownAndUnknown', { cost: known, count: item.unknown_cost_requests })
}

const amountText = (row: Row): string => {
  if (row.amount_unknown_requests >= row.requests) return t('analytics.speechUsage.unknown')
  const amount = t(`analytics.speechUsage.units.${row.unit}`, { amount: formatNumber(row.amount) })
  if (!row.amount_unknown_requests) return amount
  return t('analytics.speechUsage.knownAndUnknown', { cost: amount, count: row.amount_unknown_requests })
}

const load = async () => {
  try {
    usage.value = await apiClient.call('get', '/api/analytics/cost/speech')
    failedToLoad.value = false
  } catch (error) {
    failedToLoad.value = true
    logger.error('Failed to fetch speech usage:', error)
  }
}

onMounted(load)
</script>

<style scoped>
.speech-note {
  color: var(--text-secondary);
  font-size: var(--text-sm);
}

.speech-total {
  color: var(--text-primary);
  font-weight: 600;
}

.speech-table {
  width: 100%;
  border-collapse: collapse;
}

.speech-table th,
.speech-table td {
  padding: var(--spacing-3);
  text-align: start;
  border-bottom: 1px solid var(--border-default);
}
</style>
