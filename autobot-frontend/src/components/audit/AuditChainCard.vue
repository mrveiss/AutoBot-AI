<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  AuditChainCard (#22006): whether the hash chain over the audit log verifies, and where it does not.
  It shows what it is given; AuditChainPanel loads the data. A state that cannot be read is "unknown", never "verified".
-->
<template>
  <BaseCard :title="$t('audit.chain.title')" :subtitle="$t('audit.chain.subtitle')" data-testid="audit-chain">
    <template #actions>
      <span role="status">
        <BaseBadge :variant="STATE_VARIANTS[state]" data-testid="audit-chain-state">{{ $t(stateKey) }}</BaseBadge>
      </span>
      <BaseButton size="sm" variant="secondary" :loading="verifying" :disabled="loading" @click="emit('verify')">
        {{ $t('audit.chain.verifyNow') }}
      </BaseButton>
    </template>

    <div class="chain-body">
      <BaseAlert v-if="verifyErrorKey" variant="error" :message="$t(verifyErrorKey)" />

      <BaseAlert v-if="unreachable" variant="warning" :message="$t(status ? 'audit.chain.unreachableOld' : 'audit.chain.unreachable')">
        <template #actions>
          <BaseButton size="sm" @click="emit('retry')">{{ $t('audit.chain.retry') }}</BaseButton>
        </template>
      </BaseAlert>
      <p v-else-if="!status">{{ $t('audit.chain.loading') }}</p>

      <template v-if="status">
        <BaseAlert v-if="note?.warning" variant="warning" :message="$t(note.key)" />
        <p v-else-if="note">{{ $t(note.key) }}</p>

        <template v-if="report && !report.ok">
          <BaseAlert variant="error" :message="t('audit.chain.failedHint', { count: findingTotal }, findingTotal)" />
          <ul class="chain-findings">
            <li v-for="(finding, index) in shownFindings" :key="index">
              <span>{{ $t(findingKey(finding.kind), { kind: finding.kind }) }}</span>
              <span class="chain-seq">{{ $t('audit.chain.atEntry', { seq: finding.seq }) }}</span>
              <BaseButton v-if="hasEntry(finding)" size="sm" variant="link" @click="emit('show-entry', finding.seq)">
                {{ $t('audit.chain.showEntry') }}
              </BaseButton>
            </li>
          </ul>
          <p v-if="findingTotal > shownFindings.length">
            {{ $t('audit.chain.findingsShown', { shown: shownFindings.length, total: findingTotal }) }}
          </p>
        </template>

        <dl class="chain-facts">
          <div v-for="fact in facts" :key="fact.label">
            <dt>{{ fact.label }}</dt>
            <dd>{{ fact.value }}</dd>
          </div>
        </dl>
      </template>
    </div>
  </BaseCard>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, type BadgeVariant } from '@autobot/ui'
import type { AuditChainFinding, AuditChainStatus } from '@/composables/useAuditApi'
import { formatDateTime, formatNumber } from '@/utils/formatHelpers'

/** What a stored result says about the chain. Only the last two say that it was checked and matches. */
type ResultState = 'noResult' | 'empty' | 'failed' | 'shorter' | 'notShared' | 'endUnchecked' | 'newVerified' | 'verified'
type ChainState = 'loading' | 'unknown' | 'running' | ResultState

/** Findings listed one by one; the total is always given. */
const FINDINGS_SHOWN = 10
const STATE_VARIANTS: Record<ChainState, BadgeVariant> = {
  loading: 'neutral',
  unknown: 'warning',
  running: 'info',
  noResult: 'neutral',
  empty: 'neutral',
  failed: 'error',
  shorter: 'warning',
  notShared: 'warning',
  endUnchecked: 'warning',
  newVerified: 'success',
  verified: 'success',
}
const STATE_KEYS: Record<ChainState, string> = {
  loading: 'audit.chain.states.loading',
  unknown: 'audit.chain.states.unknown',
  running: 'audit.chain.states.running',
  noResult: 'audit.chain.states.noResult',
  empty: 'audit.chain.states.empty',
  failed: 'audit.chain.states.failed',
  shorter: 'audit.chain.states.shorter',
  notShared: 'audit.chain.states.unknown',
  endUnchecked: 'audit.chain.states.endUnchecked',
  newVerified: 'audit.chain.states.newVerified',
  verified: 'audit.chain.states.verified',
}
// The kinds of `autobot_shared/audit_chain.py`. Maps, because a kind is the server's word: one that is not listed
// must not find a name that every object inherits.
const FINDING_KEYS = new Map([
  ['modified_row', 'audit.chain.findings.modified'],
  ['removed_row', 'audit.chain.findings.removed'],
  ['reordered_row', 'audit.chain.findings.reordered'],
  ['mac_invalid', 'audit.chain.findings.forged'],
  ['unchained_row', 'audit.chain.findings.unchained'],
  ['genesis_missing', 'audit.chain.findings.startMissing'],
  ['truncated_tail', 'audit.chain.findings.truncated'],
  ['replaced_head', 'audit.chain.findings.replaced'],
  ['published_head_invalid', 'audit.chain.findings.headInvalid'],
])
/** The kinds that name an entry which is still stored; the others say that one is missing. */
const KINDS_WITH_ENTRY = new Set(['modified_row', 'reordered_row', 'mac_invalid', 'replaced_head'])

const props = defineProps<{
  status: AuditChainStatus | null
  loading?: boolean
  /** The status could not be read. */
  unreachable?: boolean
  verifying?: boolean
  /** The i18n key of why the last "Verify now" gave no result; empty when it did. */
  verifyErrorKey?: string
}>()
const emit = defineEmits<{ verify: []; retry: []; 'show-entry': [seq: number] }>()
const { t } = useI18n()

// A clean check from before the first entry says nothing about the entries that came since.
const report = computed(() => {
  const last = props.status?.last_result
  if (!last || (last.ok && !last.chain_started && props.status!.head_seq > 0)) return null
  return last
})

function resultState(status: AuditChainStatus): ResultState {
  const last = report.value
  if (!last) return 'noResult'
  if (!last.ok) return 'failed'
  if (status.head_seq < last.head_seq) return 'shorter'
  if (last.this_process_only) return 'notShared'
  if (!last.chain_started) return 'empty'
  if (last.tail_check !== 'matched') return 'endUnchecked'
  return last.from_seq > 1 ? 'newVerified' : 'verified'
}
const known = computed(() => (props.status ? resultState(props.status) : null))
const state = computed<ChainState>(() => {
  if (props.verifying) return 'running'
  if (props.unreachable) return 'unknown'
  return known.value ?? 'loading'
})
const stateKey = computed(() => STATE_KEYS[state.value])

const note = computed<{ key: string; warning?: boolean } | null>(() => {
  if (known.value === 'noResult') return { key: 'audit.chain.noResultHint' }
  if (known.value === 'empty') return { key: 'audit.chain.emptyHint' }
  if (known.value === 'newVerified') return { key: 'audit.chain.newVerifiedHint' }
  if (known.value === 'shorter') return { key: 'audit.chain.shorterHint', warning: true }
  if (known.value === 'notShared') return { key: 'audit.chain.notSharedHint', warning: true }
  if (known.value !== 'endUnchecked') return null
  const rebuilt = report.value?.tail_check === 'rebuilt'
  return { key: rebuilt ? 'audit.chain.tailRebuilt' : 'audit.chain.tailUnknown', warning: true }
})

const shownFindings = computed(() => (report.value?.findings ?? []).slice(0, FINDINGS_SHOWN))
const findingTotal = computed(() => {
  const counted = Object.values(report.value?.finding_counts ?? {}).reduce((sum, count) => sum + count, 0)
  return Math.max(counted, report.value?.findings.length ?? 0)
})

function findingKey(kind: string): string {
  // One kind covers both: more entries without a place in the chain than when it began, or fewer.
  const fewer = (report.value?.unchained_count ?? 0) < (report.value?.pre_chain_count ?? 0)
  if (kind === 'unchained_row' && fewer) return 'audit.chain.findings.preChainMissing'
  return FINDING_KEYS.get(kind) ?? 'audit.chain.findings.other'
}

// Number 0 is the start of the chain, which is no entry.
function hasEntry(finding: AuditChainFinding): boolean {
  return KINDS_WITH_ENTRY.has(finding.kind) && finding.seq !== 0
}

const facts = computed(() => {
  const latestEntry = { label: t('audit.chain.headSeq'), value: formatNumber(props.status?.head_seq ?? 0) }
  const last = report.value
  if (!last) return [latestEntry]
  const checked = [
    { label: t('audit.chain.checkedAt'), value: formatDateTime(last.checked_at) },
    latestEntry,
    { label: t('audit.chain.rowsChecked'), value: formatNumber(last.rows_checked) },
    { label: t('audit.chain.fromSeq'), value: formatNumber(last.from_seq) },
    { label: t('audit.chain.preChain'), value: formatNumber(last.pre_chain_count) },
  ]
  if (last.mark_rebuilt_at) checked.push({ label: t('audit.chain.rebuiltAt'), value: formatDateTime(last.mark_rebuilt_at) })
  return checked
})
</script>

<style scoped>
.chain-body {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
  font-size: var(--text-sm);
}

.chain-findings {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
  margin: 0;
  padding: 0;
  list-style: none;
}

.chain-findings li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--spacing-3);
}

.chain-seq,
.chain-facts dt {
  color: var(--text-secondary);
}

.chain-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: var(--spacing-3);
  margin: 0;
}

.chain-facts dd {
  margin: 0;
  color: var(--text-primary);
}
</style>
