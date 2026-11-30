<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div class="cost-dashboard">
    <div class="dash-header">
      <h2 class="view-title">{{ $t('llc.cost.title') }}</h2>
      <button class="btn-export" @click="exportCsv">{{ $t('llc.cost.exportCsv') }}</button>
    </div>

    <div v-if="!companyId" class="state-msg">{{ $t('llc.cost.selectCompany') }}</div>

    <template v-else>
    <!-- Summary cards -->
    <div class="summary-cards">
      <div class="summary-card">
        <div class="card-label">{{ $t('llc.cost.totalThisMonth') }}</div>
        <div class="card-value">${{ totalThisMonth.toFixed(4) }}</div>
      </div>
      <div class="summary-card">
        <div class="card-label">{{ $t('llc.cost.byCompany') }}</div>
        <div class="card-value">${{ totalByCompany.toFixed(4) }}</div>
        <div class="card-sub">{{ companyId }}</div>
      </div>
      <div v-if="totalTokensThisMonth > 0" class="summary-card">
        <div class="card-label">{{ $t('llc.cost.totalTokens') }}</div>
        <div class="card-value">{{ formatTokens(totalTokensThisMonth) }}</div>
        <div class="card-sub">{{ $t('llc.cost.tokenModeAgents', { count: tokenModeAgents }) }}</div>
      </div>
      <div
        v-for="agent in topAgents"
        :key="agent.id"
        class="summary-card"
      >
        <div class="card-label">{{ agent.name }}</div>
        <div class="card-value">${{ agent.cost.toFixed(4) }}</div>
        <div class="card-sub">{{ $t('llc.cost.topAgent') }}</div>
      </div>
    </div>

    <!-- Budget health -->
    <div v-if="budgets.length > 0" class="budget-section">
      <h3 class="section-title">{{ $t('llc.cost.budgetHealth') }}</h3>
      <div class="budget-rows">
        <div v-for="b in budgets" :key="b.agent_id" class="budget-row">
          <span class="budget-agent">{{ b.agent_name ?? b.agent_id }}</span>
          <span class="mode-badge" :class="`mode-${b.budget_mode}`">
            {{ b.budget_mode === 'tokens' ? $t('llc.cost.tokensBadge') : '$' }}
          </span>
          <div class="gauge-track">
            <div
              class="gauge-fill"
              :class="{ 'gauge-warn': budgetPct(b) >= 80, 'gauge-over': budgetPct(b) >= 100 }"
              :style="{ width: Math.min(budgetPct(b), 100) + '%' }"
            />
          </div>
          <span class="gauge-label" :class="{ 'text-warn': budgetPct(b) >= 80 }">
            {{ budgetPct(b).toFixed(0) }}%
            <span v-if="budgetPct(b) >= 80"> ⚠</span>
          </span>
          <span class="budget-amounts">
            <template v-if="b.budget_mode === 'tokens'">
              {{ formatTokens(b.tokens_spent) }} / {{ b.token_limit !== null ? formatTokens(b.token_limit) : '—' }}
              <span v-if="parseFloat(b.budget_spent) > 0" class="shadow-cost">
                (~${{ parseFloat(b.budget_spent).toFixed(2) }})
              </span>
            </template>
            <template v-else>
              ${{ parseFloat(b.budget_spent).toFixed(4) }} / ${{ parseFloat(b.budget_limit).toFixed(4) }}
            </template>
          </span>
          <button class="btn-settings" :title="$t('llc.cost.editSettings')" @click="openSettings(b)">⚙</button>
        </div>
      </div>
    </div>

    <!-- Budget settings modal -->
    <BaseModal
      :close-label="t('ui.modal.closeDialog')"
      :model-value="settingsModal.visible"
      :title="$t('llc.cost.settingsTitle')"
      size="sm"
      @close="closeSettings"
    >
        <div class="modal-agent-name">{{ settingsModal.budget?.agent_name ?? settingsModal.budget?.agent_id }}</div>

        <div class="field-group">
          <label class="field-label">{{ $t('llc.cost.budgetMode') }}</label>
          <div class="mode-toggle">
            <button
              :class="{ active: settingsForm.budget_mode === 'dollars' }"
              @click="settingsForm.budget_mode = 'dollars'"
            >
              {{ $t('llc.cost.dollarLimit') }}
            </button>
            <button
              :class="{ active: settingsForm.budget_mode === 'tokens' }"
              @click="settingsForm.budget_mode = 'tokens'"
            >
              {{ $t('llc.cost.tokenLimit') }}
            </button>
          </div>
        </div>

        <div v-if="settingsForm.budget_mode === 'dollars'" class="field-group">
          <label class="field-label">{{ $t('llc.cost.monthlyDollarLimit') }}</label>
          <div class="input-prefix-wrap">
            <span class="input-prefix">$</span>
            <input
              v-model.number="settingsForm.budget_limit"
              type="number"
              step="1"
              min="0"
              class="field-input with-prefix"
            />
          </div>
        </div>

        <div v-else class="field-group">
          <label class="field-label">{{ $t('llc.cost.monthlyTokenLimit') }}</label>
          <input
            v-model.number="settingsForm.token_limit"
            type="number"
            step="100000"
            :min="TOKEN_LIMIT_MIN"
            class="field-input"
            :placeholder="$t('llc.cost.tokenLimitPlaceholder')"
          />
          <p class="field-hint">{{ $t(limitHintKey(settingsModal.budget?.token_limit)) }}</p>
        </div>

        <div class="field-group">
          <label class="field-label">{{ $t('llc.cost.alertThreshold', { pct: settingsForm.alert_threshold_pct }) }}</label>
          <input
            v-model.number="settingsForm.alert_threshold_pct"
            type="range"
            min="0"
            max="100"
            step="5"
            class="field-range"
          />
        </div>

        <div v-if="settingsModal.error" class="modal-error" role="alert">{{ settingsModal.error }}</div>
        <p v-if="settingsModal.notice" class="field-hint" role="status" data-testid="budget-raise-pending">{{ settingsModal.notice }}</p>

        <template #actions>
          <button class="btn-secondary" @click="closeSettings">{{ $t('llc.cost.cancel') }}</button>
          <button class="btn-primary" :disabled="settingsModal.saving || !!settingsModal.notice" @click="saveBudgetSettings">
            {{ settingsModal.saving ? $t('llc.cost.saving') : $t('llc.cost.save') }}
          </button>
        </template>
    </BaseModal>

    <!-- #14599: what the mapped operation costs to run. A sum over the steps
         the canvas shows, from the same derivation the per-step panel uses. -->
    <div class="chart-section" data-testid="step-rollup">
      <h3 class="section-title">{{ $t('llc.cost.stepRollup') }}</h3>

      <p v-if="rollupFailed" class="state-msg" data-testid="step-rollup-unavailable">
        {{ $t('llc.cost.stepRollupUnavailable') }}
      </p>
      <p
        v-else-if="rollupByRole.length === 0"
        class="state-msg"
        data-testid="step-rollup-empty"
      >
        {{ $t('llc.cost.stepRollupEmpty') }}
      </p>

      <template v-else>
        <div v-for="group in rollupGroups" :key="group.key" :data-testid="`step-rollup-${group.key}`">
          <h4 class="rollup-heading">{{ group.title }}</h4>
          <table class="cost-table">
            <thead>
              <tr>
                <th>{{ group.columnLabel }}</th>
                <th>{{ $t('llc.cost.perMonth') }}</th>
                <th>{{ $t('llc.cost.coverage') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="bucket in group.buckets" :key="bucket.key">
                <td>{{ bucket.label }}</td>
                <td class="num-cell">
                  <template v-if="bucket.is_mixed_currency">
                    <div v-for="entry in bucket.per_currency" :key="entry.currency">{{ $t('llc.cost.currencyAmount', { amount: entry.per_month, currency: entry.currency }) }}</div>
                  </template>
                  <template v-else>
                    {{ bucket.per_month }}
                    <span v-if="bucket.currencies.length">{{ bucket.currencies.join(' / ') }}</span>
                  </template>
                </td>
                <!-- Coverage sits beside every total, never behind a tooltip: a
                     partial figure presented alone reads as a complete one. -->
                <td :data-testid="`rollup-coverage-${group.key}-${bucket.key}`">
                  <span v-if="bucket.is_complete">{{ $t('llc.cost.coverageComplete') }}</span>
                  <span v-else>
                    {{ $t('llc.cost.coveragePartial', { costed: bucket.costed, total: bucket.total_steps }) }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="state-msg" data-testid="step-rollup-tool-note">
          {{ $t('llc.cost.stepRollupToolNote') }}
        </p>
      </template>
    </div>

    <!-- Bar chart: daily spend -->
    <div class="chart-section">
      <h3 class="section-title">{{ $t('llc.cost.dailySpend') }}</h3>
      <!-- #13617: gated on rows actually carrying dates. `dailyBars` always
           returns thirty entries, so the old `length === 0` branch could never
           fire and undated rows drew thirty empty bars — which states "no spend
           in thirty days" when the truth is that spend is not dated at all. -->
      <div v-if="!hasDatedEvents" class="state-msg" data-testid="cost-no-dated-events">
        {{ $t('llc.cost.noDatedEvents') }}
      </div>
      <div v-else-if="dailyBars.length === 0" class="state-msg">{{ $t('llc.cost.noSpendData') }}</div>
      <div v-else class="bar-chart" data-testid="cost-bar-chart">
        <div
          v-for="bar in dailyBars"
          :key="bar.date"
          class="bar-col"
          :title="`${bar.date}: $${bar.amount.toFixed(4)}`"
        >
          <div class="bar-fill" :style="{ height: bar.heightPct + '%' }" />
          <div class="bar-label">{{ bar.shortDate }}</div>
        </div>
      </div>
    </div>

    <!-- Filters -->
    <div class="table-filters">
      <select v-model="filters.agent" class="filter-select">
        <option value="">{{ $t('llc.cost.allAgents') }}</option>
        <option v-for="a in agentOptions" :key="a" :value="a">{{ a }}</option>
      </select>
      <!-- Hidden rather than disabled: a date filter over undated rows can
           only ever empty the table, which reads as "no data". -->
      <template v-if="hasDatedEvents">
        <input v-model="filters.dateFrom" type="date" class="filter-date" data-testid="cost-date-from" />
        <span class="date-sep">{{ $t('llc.cost.to') }}</span>
        <input v-model="filters.dateTo" type="date" class="filter-date" data-testid="cost-date-to" />
      </template>
    </div>

    <!-- Cost events table -->
    <div class="table-wrapper">
      <div v-if="costEventsUnavailable" class="state-msg">
        {{ $t('llc.cost.costEventsUnavailable') }}
      </div>
      <table v-else class="cost-table">
        <thead>
          <tr>
            <th>{{ $t('llc.cost.colDate') }}</th>
            <th>{{ $t('llc.cost.colAgent') }}</th>
            <th>{{ $t('llc.cost.colWorkItem') }}</th>
            <th>{{ $t('llc.cost.colModel') }}</th>
            <th>{{ $t('llc.cost.colProvider') }}</th>
            <th>{{ $t('llc.cost.colInputTokens') }}</th>
            <th>{{ $t('llc.cost.colOutputTokens') }}</th>
            <th>{{ $t('llc.cost.colCost') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="isLoading">
            <td colspan="8" class="state-msg">{{ $t('llc.cost.loading') }}</td>
          </tr>
          <tr v-else-if="filteredEvents.length === 0">
            <td colspan="8" class="state-msg">{{ $t('llc.cost.noEvents') }}</td>
          </tr>
          <tr v-for="ev in filteredEvents" :key="ev.id">
            <td>{{ formatDate(ev.created_at) || '—' }}</td>
            <td>{{ ev.agent_id }}</td>
            <td>{{ ev.work_item_id ?? '—' }}</td>
            <td>{{ ev.model ?? '—' }}</td>
            <td>{{ ev.provider ?? '—' }}</td>
            <td class="num-cell">{{ tokenCell(ev.input_tokens) }}</td>
            <td class="num-cell">{{ tokenCell(ev.output_tokens) }}</td>
            <td class="num-cell">${{ costOf(ev).toFixed(6) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, reactive, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { createDateFormatter, isoDateStamp } from '@/utils/formatHelpers'
import { BaseModal } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import type { components } from '@/types/generated/api'
import { isPendingApproval } from '@/utils/pendingApproval'
import { limitPatchBody, limitHintKey, tokenLimitInvalid, tokenLimitPct, TOKEN_LIMIT_MIN } from './budgetLimitRequest'

const logger = createLogger('CostDashboard')
const api = useApiClient()
const route = useRoute()
const { t } = useI18n()

const props = defineProps<{ companyId?: string }>()
const companyId = computed(() => (route.params.companyId as string) ?? props.companyId ?? '')

interface BudgetEntry {
  agent_id: string
  agent_name?: string
  budget_mode: 'dollars' | 'tokens'
  budget_limit: string
  budget_spent: string
  token_limit: number | null
  tokens_spent: number
  remaining: string
  is_over_limit: boolean
  alert_triggered: boolean
  alert_threshold: number
}

/**
 * A row from `/api/llc/cost-events` (#13617).
 *
 * Nullable where the server genuinely has nothing to send: today these rows
 * are per-agent budget *totals*, not a per-event log, so there is no date, no
 * single model, and no input/output split. Declaring those non-null is what
 * let the view read `undefined` off every field and crash on the first row.
 */
interface CostEvent {
  id: string
  agent_id: string
  work_item_id?: string | null
  model?: string | null
  provider?: string | null
  input_tokens?: number | null
  output_tokens?: number | null
  /** Total tokens against the budget, when the in/out split is unknown. */
  tokens_spent?: number | null
  cost: number
  created_at?: string | null
  /** What this row is — `budget_summary` means a running total, not an event. */
  source?: string | null
}

const budgets = ref<BudgetEntry[]>([])
const costEvents = ref<CostEvent[]>([])

/**
 * What the mapped operation costs to run, by role and by tool (#14599).
 *
 * Every bucket reports its coverage next to its total. A step nobody measured
 * is excluded from the sum and counted in `not_costable` — never folded in as
 * zero, which would make a partial total indistinguishable from a complete one.
 */
type RollupBucket = components['schemas']['RollupBucketOut']
const rollupByRole = ref<RollupBucket[]>([])
const rollupByTool = ref<RollupBucket[]>([])
/** The request did not answer — distinct from answering "nothing is mapped". */
const rollupFailed = ref(false)

/** The two groupings, so the table markup is written once rather than twice. */
const rollupGroups = computed(() => [
  { key: 'role', title: t('llc.cost.byRole'), columnLabel: t('llc.cost.role'), buckets: rollupByRole.value },
  { key: 'tool', title: t('llc.cost.byTool'), columnLabel: t('llc.cost.tool'), buckets: rollupByTool.value },
])
const isLoading = ref(false)
const costEventsUnavailable = ref(false)
const filters = ref({ agent: '', dateFrom: '', dateTo: '' })

const settingsModal = reactive({
  visible: false,
  budget: null as BudgetEntry | null,
  saving: false,
  error: '',
  notice: '',
})

const settingsForm = reactive({
  budget_mode: 'dollars' as 'dollars' | 'tokens',
  budget_limit: 0,
  token_limit: null as number | null | '',
  alert_threshold_pct: 80,
})

function budgetPct(b: BudgetEntry): number {
  if (b.budget_mode === 'tokens' && b.token_limit !== null) return tokenLimitPct(b.tokens_spent, b.token_limit)
  const limit = parseFloat(b.budget_limit)
  const spent = parseFloat(b.budget_spent)
  return limit > 0 ? (spent / limit) * 100 : 0
}

function formatTokens(n: number | null): string {
  if (n === null) return '—'
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`
  return n.toLocaleString()
}

const totalTokensThisMonth = computed(() =>
  budgets.value.reduce((s, b) => s + b.tokens_spent, 0)
)

const tokenModeAgents = computed(() =>
  budgets.value.filter(b => b.budget_mode === 'tokens').length
)

/** A row's cost as a number, or 0 — never NaN leaking into a total. */
function costOf(ev: CostEvent): number {
  const n = typeof ev.cost === 'number' ? ev.cost : Number(ev.cost)
  return Number.isFinite(n) ? n : 0
}

/**
 * Whether any row carries a date (#13617).
 *
 * False for budget summaries, which have no timestamp. The 30-day chart and
 * the date filters are gated on this: rendering them against undated rows
 * draws thirty empty bars, and "no spend for thirty days" is a different
 * claim from "spend is not dated", which is the one that is true.
 */
const hasDatedEvents = computed(() => costEvents.value.some(ev => Boolean(ev.created_at)))

const totalThisMonth = computed(() => {
  const now = new Date()
  return costEvents.value
    .filter(ev => {
      if (!ev.created_at) return false
      const d = new Date(ev.created_at)
      // No explicit Invalid-Date check: `getMonth()` on one returns NaN and
      // every comparison against NaN is false, so a malformed date is already
      // excluded. An added `Number.isNaN` guard would be a line that cannot
      // change the outcome, and cannot be covered by any test.
      return d.getMonth() === now.getMonth() && d.getFullYear() === now.getFullYear()
    })
    .reduce((s, ev) => s + costOf(ev), 0)
})

const totalByCompany = computed(() => costEvents.value.reduce((s, ev) => s + costOf(ev), 0))

const agentTotals = computed(() => {
  const map: Record<string, number> = {}
  for (const ev of costEvents.value) {
    map[ev.agent_id] = (map[ev.agent_id] ?? 0) + costOf(ev)
  }
  return map
})

const topAgents = computed(() =>
  Object.entries(agentTotals.value)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 3)
    .map(([id, cost]) => ({ id, name: id, cost }))
)

const agentOptions = computed(() => [...new Set(costEvents.value.map(ev => ev.agent_id))])

const filteredEvents = computed(() => {
  return costEvents.value.filter(ev => {
    if (filters.value.agent && ev.agent_id !== filters.value.agent) return false
    // An undated row cannot satisfy a date bound. It is kept rather than
    // dropped: the filters are hidden when nothing is dated, so a hidden
    // filter must never silently empty the table.
    if (ev.created_at) {
      if (filters.value.dateFrom && ev.created_at < filters.value.dateFrom) return false
      if (filters.value.dateTo && ev.created_at > filters.value.dateTo + 'T23:59:59') return false
    }
    return true
  })
})

const dailyBars = computed(() => {
  const map: Record<string, number> = {}
  const now = new Date()
  for (let i = 29; i >= 0; i--) {
    const d = new Date(now)
    d.setDate(d.getDate() - i)
    const key = isoDateStamp(d)
    map[key] = 0
  }
  for (const ev of costEvents.value) {
    if (!ev.created_at) continue
    const key = ev.created_at.slice(0, 10)
    if (key in map) map[key] += costOf(ev)
  }
  const entries = Object.entries(map)
  const max = Math.max(...entries.map(([, v]) => v), 0.0001)
  return entries.map(([date, amount]) => ({
    date,
    amount,
    shortDate: date.slice(5),
    heightPct: (amount / max) * 100,
  }))
})

const formatDate = createDateFormatter({ kind: 'date', invalidText: '' })

/** A token count for display, or an em dash when the split is not recorded. */
function tokenCell(value: number | null | undefined): string {
  return typeof value === 'number' ? formatTokens(value) : '—'
}

function exportCsv() {
  const rows = [
    ['Date', 'Agent', 'Work Item', 'Model', 'Provider', 'Input Tokens', 'Output Tokens', 'Cost'],
    ...filteredEvents.value.map(ev => [
      formatDate(ev.created_at),
      ev.agent_id,
      ev.work_item_id ?? '',
      ev.model ?? '',
      ev.provider ?? '',
      ev.input_tokens == null ? '' : String(ev.input_tokens),
      ev.output_tokens == null ? '' : String(ev.output_tokens),
      costOf(ev).toFixed(6),
    ]),
  ]
  const csv = rows.map(r => r.map(c => `"${c.replace(/"/g, '""')}"`).join(',')).join('\n')
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `cost-events-${isoDateStamp()}.csv`
  a.click()
  URL.revokeObjectURL(url)
}

function openSettings(b: BudgetEntry) {
  settingsModal.budget = b
  settingsModal.error = settingsModal.notice = ''
  settingsForm.budget_mode = b.budget_mode
  settingsForm.budget_limit = parseFloat(b.budget_limit)
  settingsForm.token_limit = b.token_limit ? b.token_limit : null
  settingsForm.alert_threshold_pct = Math.round(b.alert_threshold * 100)
  settingsModal.visible = true
}

function closeSettings() {
  settingsModal.visible = false
  settingsModal.budget = null
  settingsModal.error = ''
}

async function saveBudgetSettings() {
  if (!settingsModal.budget) return
  settingsModal.error = settingsModal.notice = ''
  if (tokenLimitInvalid(settingsForm)) return void (settingsModal.error = t('llc.cost.tokenLimitMin', { min: TOKEN_LIMIT_MIN }))
  settingsModal.saving = true
  try {
    const result = await api.patch(`/api/llc/budget/${settingsModal.budget.agent_id}/limit`, limitPatchBody(settingsForm))
    if (isPendingApproval(result)) {
      // A company that gates budget raises answers 202: the request is filed, the limit has not moved (#8214).
      settingsModal.notice = t('llc.cost.raisePendingApproval')
      return
    }
    closeSettings()
    await fetchBudgets()
  } catch (err: unknown) {
    settingsModal.error = (err as { message?: string })?.message ?? t('llc.cost.saveFailed')
    logger.error('Budget settings save failed', err)
  } finally {
    settingsModal.saving = false
  }
}

async function fetchBudgets() {
  if (!companyId.value) return
  try {
    const data = await api.get<BudgetEntry[] | { items: BudgetEntry[] }>(`/api/llc/budget?company_id=${companyId.value}`)
    budgets.value = Array.isArray(data) ? data : (data as { items: BudgetEntry[] }).items ?? []
  } catch (err) {
    logger.warn('Budget fetch failed', err)
  }
}

async function fetchStepRollup() {
  if (!companyId.value) return
  rollupFailed.value = false
  try {
    const data = await api.get<components['schemas']['StepRollupResponse']>(
      `/api/llc/costs/step-rollup?company_id=${companyId.value}`,
    )
    // Validated before it is rendered: a payload of the wrong shape reaching
    // the template is what took the whole role detail down in #14598, and the
    // dashboard down in #13617.
    rollupByRole.value = Array.isArray(data?.by_role) ? data.by_role : []
    rollupByTool.value = Array.isArray(data?.by_tool) ? data.by_tool : []
  } catch (err) {
    logger.error('Step rollup fetch failed', err)
    rollupByRole.value = []
    rollupByTool.value = []
    rollupFailed.value = true
  }
}

async function fetchCostEvents() {
  if (!companyId.value) return
  isLoading.value = true
  try {
    const data = await api.get<CostEvent[] | { items: CostEvent[] }>(`/api/llc/cost-events?company_id=${companyId.value}`)
    costEvents.value = Array.isArray(data) ? data : (data as { items: CostEvent[] }).items ?? []
    costEventsUnavailable.value = false
  } catch (err: unknown) {
    const status = (err as { status?: number })?.status
    if (status === 404) {
      costEventsUnavailable.value = true
    } else {
      logger.error('Cost events fetch failed', err)
    }
  } finally {
    isLoading.value = false
  }
}

onMounted(async () => {
  if (!companyId.value) return
  await Promise.all([fetchBudgets(), fetchCostEvents(), fetchStepRollup()])
})
</script>

<style scoped>
.cost-dashboard {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 1.5rem;
  gap: 1.25rem;
  background: var(--bg-primary);
  color: var(--text-primary);
  overflow-y: auto;
}

.dash-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.view-title {
  font-size: var(--text-2xl);
  font-weight: 600;
  margin: 0;
}

.btn-export {
  padding: 0.4rem 1rem;
  background: var(--bg-surface);
  color: var(--text-primary);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  font-size: var(--text-sm);
  cursor: pointer;
}

.summary-cards {
  display: flex;
  gap: 1rem;
  flex-wrap: wrap;
}

.summary-card {
  flex: 1;
  min-width: 160px;
  padding: 1rem;
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.card-label {
  font-size: 0.8rem;
  color: var(--text-secondary);
  font-weight: 500;
}

.card-value {
  font-size: 1.375rem;
  font-weight: 700;
}

.card-sub {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  word-break: break-all;
}

.section-title {
  font-size: var(--text-base);
  font-weight: 600;
  margin: 0 0 0.75rem;
}

.budget-section,
.chart-section {
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
  padding: 1rem;
}

.budget-rows {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.budget-row {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  font-size: var(--text-sm);
}

.budget-agent {
  min-width: 9rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mode-badge {
  font-size: 0.7rem;
  font-weight: 600;
  padding: 0.15rem 0.45rem;
  border-radius: var(--radius-full);
  white-space: nowrap;
}

.mode-dollars {
  background: var(--costdash-mode-dollars-bg);
  color: var(--costdash-mode-dollars-text);
}

.mode-tokens {
  background: var(--costdash-mode-tokens-bg);
  color: var(--costdash-mode-tokens-text);
}

.gauge-track {
  flex: 1;
  height: 0.5rem;
  background: var(--bg-elevated);
  border-radius: var(--radius-full);
  overflow: hidden;
}

.gauge-fill {
  height: 100%;
  background: var(--color-success);
  border-radius: var(--radius-full);
  transition: width 0.3s;
}

.gauge-warn { background: var(--color-warning); }
.gauge-over { background: var(--color-error); }

.gauge-label {
  min-width: 3.5rem;
  text-align: right;
  font-size: 0.8rem;
}

.text-warn { color: var(--color-warning); font-weight: 600; }

.budget-amounts {
  min-width: 12rem;
  text-align: right;
  font-size: 0.8rem;
  color: var(--text-secondary);
}

.shadow-cost {
  color: var(--text-secondary);
  font-size: var(--text-xs);
  margin-left: 0.25rem;
}

.btn-settings {
  padding: 0.2rem 0.45rem;
  background: transparent;
  border: 1px solid var(--border-default);
  border-radius: 0.25rem;
  cursor: pointer;
  font-size: 0.85rem;
  color: var(--text-secondary);
  opacity: 0.6;
  transition: opacity 0.15s;
}

.btn-settings:hover { opacity: 1; }

/* Modal */
.modal-agent-name {
  font-size: 0.85rem;
  color: var(--text-secondary);
  margin-top: -0.5rem;
}

.field-group {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}

.field-label {
  font-size: 0.85rem;
  font-weight: 500;
}

.mode-toggle {
  display: flex;
  gap: 0;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  overflow: hidden;
}

.mode-toggle button {
  flex: 1;
  padding: 0.45rem 0.75rem;
  background: transparent;
  border: none;
  cursor: pointer;
  font-size: var(--text-sm);
  color: var(--text-secondary);
  transition: background 0.15s, color 0.15s;
}

.mode-toggle button.active {
  background: var(--color-primary);
  color: var(--text-on-primary);
}

.input-prefix-wrap {
  display: flex;
  align-items: center;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  overflow: hidden;
}

.input-prefix {
  padding: 0.45rem 0.6rem;
  background: var(--bg-elevated);
  border-right: 1px solid var(--border-default);
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.field-input {
  padding: 0.45rem 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: var(--text-sm);
  width: 100%;
}

.field-input.with-prefix {
  border: none;
  flex: 1;
}

.field-hint {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  margin: 0;
}

.field-range {
  width: 100%;
  cursor: pointer;
}

.modal-error {
  font-size: 0.825rem;
  color: var(--color-error);
  padding: 0.5rem 0.75rem;
  background: var(--color-error-bg);
  border-radius: 0.375rem;
}

.btn-primary {
  padding: 0.45rem 1.25rem;
  background: var(--color-primary);
  color: var(--text-on-primary);
  border: none;
  border-radius: 0.375rem;
  font-size: var(--text-sm);
  cursor: pointer;
  font-weight: 500;
}

.btn-primary:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.btn-secondary {
  padding: 0.45rem 1rem;
  background: transparent;
  color: var(--text-primary);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  font-size: var(--text-sm);
  cursor: pointer;
}

.bar-chart {
  display: flex;
  align-items: flex-end;
  gap: 0.125rem;
  height: 120px;
  padding-bottom: 1.25rem;
  position: relative;
}

.bar-col {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-end;
  height: 100%;
  gap: 0.2rem;
  cursor: default;
}

.bar-fill {
  width: 100%;
  background: var(--color-primary);
  border-radius: 0.125rem 0.125rem 0 0;
  min-height: 2px;
  transition: height 0.3s;
}

.bar-label {
  font-size: 0.6rem;
  color: var(--text-secondary);
  transform: rotate(-45deg);
  transform-origin: center;
  white-space: nowrap;
}

.table-filters {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  flex-wrap: wrap;
}

.filter-select,
.filter-date {
  padding: 0.4rem 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: var(--text-sm);
}

.date-sep {
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.table-wrapper {
  overflow: auto;
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
}

.cost-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--text-sm);
}

.cost-table th {
  padding: 0.625rem 0.75rem;
  text-align: left;
  font-weight: 600;
  background: var(--bg-elevated);
  border-bottom: 1px solid var(--border-default);
  white-space: nowrap;
}

.cost-table td {
  padding: 0.5rem 0.75rem;
  border-bottom: 1px solid var(--border-default);
}

.num-cell {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.state-msg {
  text-align: center;
  padding: 2rem;
  color: var(--text-secondary);
}
</style>
