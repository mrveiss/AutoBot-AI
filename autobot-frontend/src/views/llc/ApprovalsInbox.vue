<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div class="approvals-inbox">
    <div class="inbox-header">
      <div class="header-left">
        <h2 class="view-title">{{ $t('llc.approvals.title') }}</h2>
        <span v-if="pendingCount > 0" class="pending-badge">{{ pendingCount }}</span>
      </div>
      <div class="header-tabs">
        <button
          class="tab-btn"
          :class="{ active: activeTab === 'pending' }"
          @click="activeTab = 'pending'"
        >
          {{ $t('llc.approvals.tabPending') }}
        </button>
        <button
          class="tab-btn"
          :class="{ active: activeTab === 'history' }"
          @click="activeTab = 'history'"
        >
          {{ $t('llc.approvals.tabHistory') }}
        </button>
      </div>
    </div>

    <WaitingForYou />
    <ApprovalFailedOutcomes />

    <StuckFileCleanupPanel />

    <div v-if="!companyId" class="state-msg">{{ $t('llc.approvals.selectCompany') }}</div>

    <template v-else>
      <BaseAlert v-if="loadFailed" variant="error" :message="$t('llc.approvals.loadFailed')" data-testid="approvals-load-error">
        <template #actions>
          <BaseButton variant="secondary" size="sm" :disabled="isLoading" @click="fetchApprovals">{{ $t('llc.board.retry') }}</BaseButton>
        </template>
      </BaseAlert>

      <BaseAlert v-if="reloadNeeded" variant="warning" :message="$t('approvals.version.reload')" data-testid="approval-reload" />

      <!-- Filters -->
      <div class="inbox-filters">
        <select v-model="filters.type" class="filter-select">
          <option value="">{{ $t('llc.approvals.allTypes') }}</option>
          <option v-for="t in APPROVAL_TYPES" :key="t" :value="t">{{ formatType(t) }}</option>
        </select>
        <select v-if="activeTab === 'history'" v-model="filters.status" class="filter-select">
          <option value="">{{ $t('llc.approvals.allStatuses') }}</option>
          <option value="approved">{{ $t('llc.approvals.statusApproved') }}</option>
          <option value="rejected">{{ $t('llc.approvals.statusRejected') }}</option>
          <option value="changes_requested">{{ $t('llc.approvals.statusChangesRequested') }}</option>
        </select>
        <input v-model="filters.search" class="filter-search" :placeholder="$t('llc.approvals.searchPlaceholder')" type="text" />
      </div>

      <!-- Pending Tab -->
      <div v-if="activeTab === 'pending'" class="approval-list">
        <div v-if="isLoading" class="state-msg">{{ $t('llc.approvals.loading') }}</div>
        <ListEmptyState
          v-else-if="pendingCount === 0 && !loadFailed"
          icon="check-circle"
          :title="$t('llc.approvals.noPending')"
          :message="$t('llc.approvals.noPendingHint')"
          :action-label="$t('llc.approvals.seeActivity')"
          data-testid="approvals-pending-empty"
          @action="router.push({ name: 'llc-activity', params: { companyId } })"
        />
        <ListEmptyState v-else-if="pendingCount > 0 && filteredPending.length === 0" icon="search" :title="$t('llc.approvals.noMatch')" data-testid="approvals-pending-no-match" />
        <div
          v-for="item in filteredPending"
          :key="item.id"
          class="approval-card"
          :id="`inbox-card-${item.id}`"
          data-approval-card
          tabindex="-1"
        >
          <ApprovalChangedNotice v-if="versions.changed(item)" :fields="versions.changedFields(item)" @read="details.read(item)" />
          <div class="card-header">
            <span class="type-badge" :class="`type-${item.type}`">{{ formatType(item.type) }}</span>
            <span class="card-meta">{{ $t('llc.approvals.requestedBy', { id: requesterText(item) }) }}</span>
            <span class="card-meta">{{ formatDateTime(item.created_at) || '—' }}</span>
          </div>

          <ApprovalDetails :open="details.isOpen(item)" :content="item.payload" @toggle="details.toggle(item.id)" />
          <ApprovalBlockedNotice v-if="blocked.has(item.id)" :id="`inbox-cannot-${item.id}`" :reason="blocked.get(item.id)!" />

          <div class="card-actions">
            <BaseButton variant="success" size="sm"
              :disabled="processing.has(item.id) || versions.changed(item) || approveBlocked(item) || blocked.has(item.id)"
              :aria-describedby="blocked.has(item.id) ? `inbox-cannot-${item.id}` : openFirst(item) ? `inbox-reason-${item.id}` : undefined"
              @click="decide(item.id, 'approved')"
            >
              {{ $t('llc.approvals.approve') }}
            </BaseButton>
            <ApprovalOpenFirst v-if="openFirst(item)" :id="`inbox-reason-${item.id}`" :card-id="`inbox-card-${item.id}`" @open="details.show(item.id)" />
            <BaseButton variant="error" size="sm"
              :disabled="processing.has(item.id) || versions.changed(item)"
              @click="openDecisionNote(item.id, 'rejected')"
            >
              {{ $t('llc.approvals.reject') }}
            </BaseButton>
            <BaseButton variant="warning" size="sm"
              :disabled="processing.has(item.id) || versions.changed(item)"
              @click="openDecisionNote(item.id, 'changes_requested')"
            >
              {{ $t('llc.approvals.requestChanges') }}
            </BaseButton>
          </div>

          <div v-if="noteTarget?.id === item.id" class="note-form">
            <textarea
              v-model="decisionNote"
              class="note-textarea"
              :placeholder="$t('llc.approvals.notePlaceholder')"
              rows="3"
            />
            <div class="note-actions">
              <BaseButton variant="secondary" @click="noteTarget = null">{{ $t('llc.approvals.cancel') }}</BaseButton>
              <BaseButton
                :disabled="!decisionNote.trim() || processing.has(item.id) || versions.changed(item)"
                @click="submitWithNote(item.id)"
              >
                {{ $t('llc.approvals.confirm') }}
              </BaseButton>
            </div>
          </div>
        </div>
      </div>

      <!-- History Tab -->
      <div v-if="activeTab === 'history'" class="approval-list">
        <div v-if="isLoading" class="state-msg">{{ $t('llc.approvals.loading') }}</div>
        <ListEmptyState v-else-if="historyItems.length === 0 && !loadFailed" icon="history" :title="$t('llc.approvals.noHistory')" data-testid="approvals-history-empty" />
        <ListEmptyState v-else-if="historyItems.length > 0 && filteredHistory.length === 0" icon="search" :title="$t('llc.approvals.noMatch')" data-testid="approvals-history-no-match" />
        <div
          v-for="item in filteredHistory"
          :key="item.id"
          class="approval-card history-card"
        >
          <div class="card-header">
            <span class="type-badge" :class="`type-${item.type}`">{{ formatType(item.type) }}</span>
            <span class="status-badge" :class="`status-${item.status}`">{{ formatType(item.status) }}</span>
            <span class="card-meta">{{ $t('llc.approvals.decidedBy', { id: item.decided_by_agent_id ?? '—' }) }}</span>
            <span class="card-meta">{{ formatDateTime(item.decided_at ?? item.updated_at) || '—' }}</span>
          </div>
          <ApprovalDetails :open="details.isToggledOpen(item.id)" :content="item.payload" @toggle="details.toggle(item.id)" />
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { BaseAlert, BaseButton } from '@autobot/ui'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import ApprovalChangedNotice from '@/components/approvals/ApprovalChangedNotice.vue'
import ApprovalBlockedNotice from '@/components/approvals/ApprovalBlockedNotice.vue'
import ApprovalDetails from '@/components/approvals/ApprovalDetails.vue'
import ApprovalOpenFirst from '@/components/approvals/ApprovalOpenFirst.vue'
import StuckFileCleanupPanel from '@/components/llc/StuckFileCleanupPanel.vue'
import ApprovalFailedOutcomes from '@/components/approvals/ApprovalFailedOutcomes.vue'
import WaitingForYou from '@/components/approvals/WaitingForYou.vue'
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useApiClient } from '@/plugins/api'
import { focusCard, useApprovalDetails, useApprovalVersions, useReloadNotice } from '@/composables/useApprovalVersions'
import { needsDetails, readDecisionFailure, versionBody, type Versioned } from '@/utils/approvalVersion'
import { createLogger } from '@/utils/debugUtils'
import { formatDateTime } from '@/utils/formatHelpers'
import { useI18n } from 'vue-i18n'
import { useNotificationBus } from '@/composables/useNotificationBus'
import type { components } from '@/types/generated/api'

const logger = createLogger('ApprovalsInbox')
const api = useApiClient()
const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const { showToast } = useNotificationBus()

const props = defineProps<{ companyId?: string }>()
const companyId = computed(() => (route.params.companyId as string) ?? props.companyId ?? '')

const APPROVAL_TYPES = [
  'budget_increase', 'agent_spawn', 'external_api', 'code_deploy',
  'data_access', 'policy_change', 'contract_sign', 'hiring',
]

// #11367: derive from the generated OpenAPI schema.
type Approval = Versioned<components['schemas']['ApprovalResponse']>

const approvals = ref<Approval[]>([])
const isLoading = ref(false)
const activeTab = ref<'pending' | 'history'>('pending')
const processing = ref<Set<string>>(new Set())
const loadFailed = ref(false)
const filters = ref({ type: '', status: '', search: '' })
const noteTarget = ref<{ id: string; decision: string } | null>(null)
const decisionNote = ref('')

const pendingItems = computed(() => approvals.value.filter(a => a.status === 'pending'))
const historyItems = computed(() => approvals.value.filter(a => a.status !== 'pending'))
const pendingCount = computed(() => pendingItems.value.length)

// #23882: a poll or a refused decision can replace a card; it then waits to be read again.
const versions = useApprovalVersions(() => pendingItems.value)
const { needReload, reloadNeeded } = useReloadNotice(() => pendingItems.value)
const details = useApprovalDetails(versions)
const approveBlocked = (a: Approval) => needsDetails(a.type, a.payload) && !details.wasOpened(a.id)
/** Requests the server refused as no longer possible, with its reason code (#24664). */
const blocked = ref(new Map<string, string>())
const openFirst = (a: Approval) => approveBlocked(a) && !versions.changed(a) && !blocked.value.has(a.id)

const filteredPending = computed(() => {
  return pendingItems.value.filter(a => {
    if (filters.value.type && a.type !== filters.value.type) return false
    if (filters.value.search) {
      const q = filters.value.search.toLowerCase()
      if (!a.type.includes(q) && !requesterText(a).toLowerCase().includes(q)) return false
    }
    return true
  })
})

const filteredHistory = computed(() => {
  return historyItems.value.filter(a => {
    if (filters.value.type && a.type !== filters.value.type) return false
    if (filters.value.status && a.status !== filters.value.status) return false
    if (filters.value.search) {
      const q = filters.value.search.toLowerCase()
      if (!a.type.includes(q)) return false
    }
    return true
  })
})

function formatType(val: string) {
  return val.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

// The id is the verified requester (`user:<id>`); a label is only what the request called itself (#20521).
function requesterText(a: Approval): string {
  const id = a.requested_by_agent_id
  const name = a.payload?.requested_label
  return typeof name === 'string' && name ? t('approvals.requester.named', { id, name }) : id
}

function openDecisionNote(id: string, decision: string) {
  noteTarget.value = { id, decision }
  decisionNote.value = ''
}

/** False when nothing was decided and the request may still be there; the typed note is then kept. */
async function decide(id: string, decision: string, note?: string): Promise<boolean> {
  const next = new Set(processing.value)
  next.add(id)
  processing.value = next
  try {
    await api.post<unknown>(`/api/llc/approvals/${id}/decide`, {
      decision,
      ...(note ? { note } : {}),
      ...versionBody(versions.versionOf(id)),
    })
    await fetchApprovals()
    return true
  } catch (err) {
    logger.error('Decision failed', err)
    return await onRefusal(id, err)
  } finally {
    const s = new Set(processing.value)
    s.delete(id)
    processing.value = s
  }
}

async function onRefusal(id: string, err: unknown): Promise<boolean> {
  const failure = readDecisionFailure<Approval>(err)
  if (failure.outcome === 'changed') {
    approvals.value = approvals.value.map((a) => (a.id === id ? failure.current : a))
    await focusCard(`inbox-card-${id}`)
    return false
  }
  if (failure.outcome === 'blocked') {
    blocked.value.set(id, failure.reason)
    await focusCard(`inbox-card-${id}`)
    return false
  }
  if (failure.outcome === 'reload') {
    needReload(id)
    return false
  }
  if (failure.outcome === 'settled') {
    showToast(t('approvals.version.settled'), 'warning')
    await fetchApprovals()
    return true
  }
  showToast(t('llcBrowser.approvals.decideError'), 'error')
  return false
}

async function submitWithNote(id: string) {
  if (!noteTarget.value || !decisionNote.value.trim()) return
  const target = noteTarget.value
  const note = decisionNote.value
  noteTarget.value = null
  const sent = await decide(id, target.decision, note.trim())
  // A form opened on another card meanwhile holds its own note; leave it alone.
  if (noteTarget.value) return
  decisionNote.value = sent ? '' : note
  if (!sent) noteTarget.value = target
}

async function fetchApprovals() {
  if (!companyId.value) return
  isLoading.value = true
  try {
    const data = await api.get<Approval[] | { items: Approval[] }>(
      `/api/llc/approvals?company_id=${companyId.value}`
    )
    approvals.value = Array.isArray(data) ? data : (data as { items: Approval[] }).items ?? []
    loadFailed.value = false
  } catch (err) {
    logger.error('Failed to fetch approvals', err)
    loadFailed.value = true
  } finally {
    isLoading.value = false
  }
}

let pollInterval: ReturnType<typeof setInterval> | null = null

onMounted(() => {
  if (!companyId.value) return
  fetchApprovals()
  pollInterval = setInterval(fetchApprovals, 30_000)
})

onUnmounted(() => {
  if (pollInterval !== null) clearInterval(pollInterval)
})
</script>

<style scoped>
.approvals-inbox {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 1.5rem;
  gap: 1rem;
  background: var(--bg-primary);
  color: var(--text-primary);
}

.inbox-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.view-title {
  font-size: var(--text-2xl);
  font-weight: 600;
  margin: 0;
}

.pending-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.5rem;
  height: 1.5rem;
  padding: 0 0.4rem;
  background: var(--color-error-solid);
  color: white;
  font-size: var(--text-xs);
  font-weight: 700;
  border-radius: var(--radius-full);
}

.header-tabs {
  display: flex;
  gap: 0.25rem;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  overflow: hidden;
}

.tab-btn {
  padding: 0.375rem 1rem;
  font-size: var(--text-sm);
  border: none;
  background: transparent;
  color: var(--text-primary);
  cursor: pointer;
  transition: background 0.15s;
}

.tab-btn.active {
  background: var(--color-primary);
  color: var(--text-on-primary);
}

.inbox-filters {
  display: flex;
  gap: 0.75rem;
  flex-wrap: wrap;
}

.filter-select,
.filter-search {
  padding: 0.4rem 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: var(--text-sm);
}

.filter-search {
  flex: 1;
  min-width: 180px;
}

.approval-list {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  overflow-y: auto;
  flex: 1;
}

.state-msg {
  text-align: center;
  padding: 3rem;
  color: var(--text-secondary);
}

.approval-card {
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
  padding: 1rem;
  background: var(--bg-surface);
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.history-card {
  opacity: 0.85;
}

.card-header {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  flex-wrap: wrap;
}

.card-meta {
  font-size: 0.8rem;
  color: var(--text-secondary);
}

.type-badge,
.status-badge {
  display: inline-block;
  padding: 0.125rem 0.5rem;
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
  font-weight: 500;
}

/* approval type + decision palette — theme-adaptive (GH#10868) */
.type-budget_increase { background: var(--badge-approval-budget_increase-bg); color: var(--badge-approval-budget_increase-fg); }
.type-agent_spawn { background: var(--badge-approval-agent_spawn-bg); color: var(--badge-approval-agent_spawn-fg); }
.type-external_api { background: var(--badge-approval-external_api-bg); color: var(--badge-approval-external_api-fg); }
.type-code_deploy { background: var(--badge-approval-code_deploy-bg); color: var(--badge-approval-code_deploy-fg); }
.type-data_access { background: var(--badge-approval-data_access-bg); color: var(--badge-approval-data_access-fg); }
.type-policy_change { background: var(--badge-approval-policy_change-bg); color: var(--badge-approval-policy_change-fg); }
.type-contract_sign { background: var(--badge-approval-contract_sign-bg); color: var(--badge-approval-contract_sign-fg); }
.type-hiring { background: var(--badge-approval-hiring-bg); color: var(--badge-approval-hiring-fg); }

.status-approved { background: var(--badge-approval-approved-bg); color: var(--badge-approval-approved-fg); }
.status-rejected { background: var(--badge-approval-rejected-bg); color: var(--badge-approval-rejected-fg); }
.status-changes_requested { background: var(--badge-approval-changes_requested-bg); color: var(--badge-approval-changes_requested-fg); }

.card-actions {
  display: flex;
  gap: 0.5rem;
}

.note-form {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  border-top: 1px solid var(--border-default);
  padding-top: 0.75rem;
}

.note-textarea {
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: var(--text-sm);
  resize: vertical;
}

.note-actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
}
</style>
