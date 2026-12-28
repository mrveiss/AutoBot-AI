<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  MemoryLifecycleNode (#12632): one node's memory. Its most and least used facts, the decay settings
  and what the next prune would delete. Pure display. The prune table is a preview and says so: nothing
  has been deleted. A node that could not be read shows the cause and no tables, never empty ones.
-->
<template>
  <section class="flex flex-col gap-4" :aria-label="node.node" data-testid="slm-memory-node">
    <h3 class="m-0 font-mono text-base font-semibold">{{ node.node || t(`${NS}.unnamedNode`) }}</h3>
    <BaseAlert
      v-if="cause" variant="error" data-testid="slm-memory-cause"
      :title="t(`${NS}.unreadTitle`)" :message="t(`${NS}.causes.${cause}`, { status: node.http_status ?? '' })"
    />
    <template v-else>
      <BaseAlert v-if="node.degraded" variant="warning" data-testid="slm-memory-partial" :title="t(`${NS}.partialTitle`)" :message="t(`${NS}.partialBody`)" />
      <BaseAlert v-if="epochSet === false" variant="info" data-testid="slm-memory-pruning-off" :title="t(`${NS}.pruningOffTitle`)" :message="t(`${NS}.pruningOffBody`)" />

      <BaseCard :title="t(`${NS}.decay.title`)" data-testid="slm-memory-decay">
        <dl class="m-0 grid grid-cols-[repeat(auto-fit,minmax(11rem,1fr))] gap-4">
          <div v-for="stat in stats" :key="stat.key" :data-testid="`slm-memory-stat-${stat.key}`">
            <dt class="text-sm text-(--aui-color-text-muted)">{{ t(`${NS}.decay.${stat.key}`) }}</dt>
            <dd class="m-0 font-semibold tabular-nums">{{ stat.value }}</dd>
          </div>
        </dl>
      </BaseCard>

      <BaseCard v-for="end in ENDS" :key="end" :title="t(`${NS}.${end}.title`)">
        <p class="m-0 mb-3 text-sm text-(--aui-color-text-muted)">{{ t(`${NS}.${end}.note`) }}</p>
        <BaseTable
          :columns="factColumns" :rows="factRows(node.reinforcement[end])" row-key="key" :aria-label="t(`${NS}.${end}.title`)"
          :empty-title="t(`${NS}.noFacts`)" :data-testid="`slm-memory-${end}`"
        />
      </BaseCard>

      <BaseCard :title="t(`${NS}.prune.title`)">
        <BaseAlert variant="info" class="mb-3" data-testid="slm-memory-dry-run" :message="t(`${NS}.prune.dryRun`)" />
        <BaseTable
          :columns="pruneColumns" :rows="pruneRows" row-key="key" :aria-label="t(`${NS}.prune.title`)"
          :empty-title="t(`${NS}.prune.empty`)" data-testid="slm-memory-prune"
        />
      </BaseCard>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseCard, BaseTable, type BaseTableColumn } from '@autobot/ui'
import { causeKey, type LifecycleFactUsage, type NodeMemoryLifecycle } from '@/composables/useMemoryLifecycleApi'
import { formatFleetDateTime } from '@/composables/useTimezone'

const NS = 'monitoring.memoryLifecycle'
const ENDS = ['hot', 'cold'] as const
const SCORE_DIGITS = 2
const props = defineProps<{ node: NodeMemoryLifecycle }>()
const { t } = useI18n()

const cause = computed(() => causeKey(props.node))
/** null: the node did not say, so nothing is claimed about pruning. */
const epochSet = computed(() => props.node.decay.config.epoch_set)

const unknown = computed(() => t(`${NS}.notReported`))
const figure = (value: number | null | undefined, digits?: number): string =>
  value == null ? unknown.value : digits === undefined ? String(value) : value.toFixed(digits)

const pruning = computed(() => {
  if (epochSet.value == null) return unknown.value
  return t(`${NS}.decay.${epochSet.value ? 'pruningPossible' : 'pruningOff'}`)
})

const stats = computed(() => {
  const { config, last_run, last_run_unavailable } = props.node.decay
  return [
    { key: 'pruning', value: pruning.value },
    { key: 'lastRun', value: last_run_unavailable ? unknown.value : formatFleetDateTime(last_run, t(`${NS}.decay.never`)) },
    { key: 'qualityFloor', value: figure(config.quality_floor, SCORE_DIGITS) },
    { key: 'maxAgeDays', value: figure(config.max_age_days) },
    { key: 'maxPerRun', value: figure(config.max_per_run) },
    { key: 'scanLimit', value: figure(config.scan_limit) },
  ]
})

const factColumns = computed<BaseTableColumn[]>(() => [
  { key: 'fact', label: t(`${NS}.col.fact`), monospace: true },
  { key: 'score', label: t(`${NS}.col.score`), numeric: true },
  { key: 'quality', label: t(`${NS}.col.quality`), numeric: true },
  { key: 'accesses', label: t(`${NS}.col.accesses`), numeric: true },
  { key: 'last', label: t(`${NS}.col.last`) },
])

function factRows(facts: readonly LifecycleFactUsage[]) {
  return facts.map((fact, index) => ({
    key: `${index}:${fact.fact_id}`,
    fact: fact.fact_id ?? unknown.value,
    score: figure(fact.effective_score, SCORE_DIGITS),
    quality: figure(fact.quality_score, SCORE_DIGITS),
    accesses: figure(fact.access_count),
    last: formatFleetDateTime(fact.last_accessed, t(`${NS}.never`)),
  }))
}

const pruneColumns = computed<BaseTableColumn[]>(() => [
  { key: 'fact', label: t(`${NS}.col.fact`), monospace: true },
  { key: 'reasons', label: t(`${NS}.col.reasons`), wrap: true },
])
const pruneRows = computed(() =>
  props.node.decay.prune_preview.map((candidate, index) => ({
    key: `${index}:${candidate.fact_id}`,
    fact: candidate.fact_id ?? unknown.value,
    reasons: candidate.reasons.join('; '),
  })),
)
</script>
