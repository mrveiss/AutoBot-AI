<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #14599, #14847: what the mapped operation costs: labour, tools and the total, with which half is not
  recorded, and the by-role and by-tool tables. Nothing recorded is never shown as 0, and currencies
  are listed side by side, never added.
-->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, BaseTable, type BaseTableColumn, type TableRow } from '@autobot/ui'
import type { components } from '@/types/generated/api'

type RollupBucket = components['schemas']['RollupBucketOut']
type Totals = components['schemas']['OperationTotalsOut']

const props = defineProps<{
  failed: boolean
  loading?: boolean
  byRole: RollupBucket[]
  byTool: RollupBucket[]
  totals: Totals | null
}>()
const emit = defineEmits<{ (e: 'retry'): void }>()
const { t } = useI18n()

const halves = computed(() => {
  if (!props.totals) return []
  return [
    { key: 'labour', title: t('llc.toolScreens.labour'), half: props.totals.labour },
    { key: 'tools', title: t('llc.toolScreens.tools'), half: props.totals.tools },
  ]
})
const hasTotals = computed(() => Boolean(props.totals) && props.totals?.total.coverage !== 'nothing_to_cost')
const notRecordedHalves = computed(() =>
  (props.totals?.total.missing ?? []).map((name) => t(`llc.toolScreens.halfMissing.${name}`)),
)
const groups = computed(() => [
  { key: 'role', title: t('llc.cost.byRole'), columnLabel: t('llc.cost.role'), buckets: props.byRole },
  { key: 'tool', title: t('llc.cost.byTool'), columnLabel: t('llc.cost.tool'), buckets: props.byTool },
])

const amountText = (amount: string, currency: string): string =>
  t('llc.toolScreens.perMonthAmount', { amount, currency })
/** What stands where no amount does: never a zero. */
const emptyText = (coverage: string): string =>
  t(coverage === 'nothing_to_cost' ? 'llc.toolScreens.nothingToCost' : 'llc.toolScreens.notRecorded')

const bucketOf = (row: TableRow): RollupBucket => row as RollupBucket

function columnsFor(group: { key: string; columnLabel: string }): BaseTableColumn[] {
  const own = group.key === 'tool' ? [{ key: 'ownCost', label: t('llc.toolScreens.ownCost') }] : []
  return [
    { key: 'label', label: group.columnLabel, wrap: true },
    { key: 'perMonth', label: t('llc.cost.perMonth') },
    ...own,
    { key: 'coverage', label: t('llc.cost.coverage') },
  ]
}

const coverageText = (bucket: RollupBucket): string =>
  bucket.is_complete
    ? t('llc.cost.coverageComplete')
    : t('llc.cost.coveragePartial', { costed: bucket.costed, total: bucket.total_steps })

function toolCostText(bucket: RollupBucket): string {
  const cost = bucket.tool_cost
  if (!cost || cost.per_month === null || !cost.currency) return t('llc.toolScreens.notRecorded')
  return amountText(cost.per_month, cost.currency)
}
</script>

<template>
  <div class="flex flex-col gap-3" data-testid="step-rollup">
    <h3 class="m-0 text-base text-autobot-text-primary">{{ t('llc.cost.stepRollup') }}</h3>

    <div v-if="failed" class="flex flex-col items-start gap-2">
      <p class="m-0 text-autobot-text-secondary" data-testid="step-rollup-unavailable">
        {{ t('llc.cost.stepRollupUnavailable') }}
      </p>
      <BaseButton variant="secondary" size="sm" data-testid="step-rollup-retry" @click="emit('retry')">
        {{ t('common.retry') }}
      </BaseButton>
    </div>
    <p v-else-if="loading && byRole.length === 0 && !hasTotals" class="m-0 text-autobot-text-secondary"
      role="status" data-testid="step-rollup-loading">
      {{ t('llc.toolScreens.loading') }}
    </p>
    <p v-else-if="byRole.length === 0 && !hasTotals" class="m-0 text-autobot-text-secondary"
      data-testid="step-rollup-empty">
      {{ t('llc.cost.stepRollupEmpty') }}
    </p>

    <template v-else>
      <dl v-if="totals" class="m-0 flex flex-wrap gap-4">
        <div v-for="item in halves" :key="item.key" :data-testid="`rollup-total-${item.key}`">
          <dt class="text-sm text-autobot-text-secondary">{{ item.title }}</dt>
          <dd class="m-0">
            <span v-if="!item.half.per_currency.length">{{ emptyText(item.half.coverage) }}</span>
            <span v-for="e in item.half.per_currency" :key="e.currency" class="block">
              {{ amountText(e.per_month, e.currency) }}
            </span>
            <span v-if="item.half.coverage === 'partial'" class="block text-sm text-autobot-text-muted">
              {{ t('llc.toolScreens.partCosted', {
                costed: item.half.costed,
                total: item.half.costed + item.half.not_recorded,
              }) }}
            </span>
          </dd>
        </div>
        <div data-testid="rollup-total-total">
          <dt class="text-sm text-autobot-text-secondary">{{ t('llc.toolScreens.total') }}</dt>
          <dd class="m-0">
            <span v-if="!totals.total.per_currency.length">{{ emptyText(totals.total.coverage) }}</span>
            <span v-for="e in totals.total.per_currency" :key="e.currency" class="block">
              {{ amountText(e.per_month, e.currency) }}
            </span>
            <span v-for="text in notRecordedHalves" :key="text" class="block text-sm text-autobot-text-muted"
              data-testid="rollup-missing">{{ text }}</span>
          </dd>
        </div>
      </dl>

      <template v-if="byRole.length">
        <p class="m-0 text-sm text-autobot-text-muted">{{ t('llc.toolScreens.bucketsLabourOnly') }}</p>
        <div v-for="group in groups" :key="group.key" :data-testid="`step-rollup-${group.key}`">
          <h4 class="m-0 mb-1 text-sm text-autobot-text-primary">{{ group.title }}</h4>
          <BaseTable :columns="columnsFor(group)" :rows="group.buckets" row-key="key" size="compact"
            :aria-label="group.title">
            <template #cell-label="{ row }">{{ bucketOf(row).label }}</template>
            <template #cell-perMonth="{ row }">
              <div class="num-cell">
                <template v-if="bucketOf(row).is_mixed_currency">
                  <div v-for="entry in bucketOf(row).per_currency" :key="entry.currency">
                    {{ t('llc.cost.currencyAmount', { amount: entry.per_month, currency: entry.currency }) }}
                  </div>
                </template>
                <template v-else-if="bucketOf(row).costed === 0">{{ t('llc.toolScreens.notRecorded') }}</template>
                <template v-else>
                  {{ bucketOf(row).per_month }}
                  <span v-if="bucketOf(row).currencies.length">{{ bucketOf(row).currencies.join(' / ') }}</span>
                </template>
              </div>
            </template>
            <template #cell-ownCost="{ row }">
              <span :data-testid="`rollup-own-cost-${bucketOf(row).key}`">{{ toolCostText(bucketOf(row)) }}</span>
            </template>
            <!-- Coverage sits beside every total: a partial figure alone reads as a complete one. -->
            <template #cell-coverage="{ row }">
              <span :data-testid="`rollup-coverage-${group.key}-${bucketOf(row).key}`">
                {{ coverageText(bucketOf(row)) }}
              </span>
            </template>
          </BaseTable>
        </div>
        <p class="m-0 text-autobot-text-secondary" data-testid="step-rollup-tool-note">
          {{ t('llc.cost.stepRollupToolNote') }}
        </p>
      </template>
    </template>
  </div>
</template>
