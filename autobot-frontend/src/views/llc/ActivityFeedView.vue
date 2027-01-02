<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<!-- Author: mrveiss -->
<!--
  GH#11356: Company OS company-wide Activity feed.

  Dedicated operator view over the LLC activity log (GH#8216,
  autobot-backend/llc/api/activity.py: GET /companies/{id}/activity) — a
  paginated, filterable audit trail (actor / entity / action). Company-scoped
  via :companyId so the LlcSidebar stays mounted (#10750 B3).

  Live (#11371): new rows arrive on the company's /ws/live channel company:{id}.
  While that connection is down, auto-refresh polls instead.
-->
<template>
  <div class="activity-feed">
    <div class="feed-header">
      <h2 class="view-title">{{ $t('llc.activity.title') }}</h2>
      <div class="feed-header-actions">
        <label class="poll-toggle">
          <input type="checkbox" :checked="autoRefresh" @change="toggleAutoRefresh" />
          {{ $t('llc.activity.autoRefresh') }}
        </label>
        <BaseButton variant="secondary" size="sm" :disabled="isLoading" @click="reload">
          {{ isLoading ? $t('llc.activity.refreshing') : $t('llc.activity.refresh') }}
        </BaseButton>
      </div>
    </div>

    <div class="feed-filters">
      <label class="filter">
        <span>{{ $t('llc.activity.filterActor') }}</span>
        <select v-model="filters.actor_type" @change="applyFilters">
          <option value="">{{ $t('llc.activity.actorAll') }}</option>
          <option value="agent">{{ $t('llc.activity.actorAgent') }}</option>
          <option value="user">{{ $t('llc.activity.actorUser') }}</option>
          <option value="system">{{ $t('llc.activity.actorSystem') }}</option>
        </select>
      </label>
      <label class="filter">
        <span>{{ $t('llc.activity.filterEntity') }}</span>
        <input
          v-model.trim="filters.entity_type"
          type="text"
          :placeholder="$t('llc.activity.filterEntityPlaceholder')"
          @keyup.enter="applyFilters"
        />
      </label>
      <label class="filter">
        <span>{{ $t('llc.activity.filterAction') }}</span>
        <input
          v-model.trim="filters.action"
          type="text"
          :placeholder="$t('llc.activity.filterActionPlaceholder')"
          @keyup.enter="applyFilters"
        />
      </label>
      <BaseButton variant="secondary" size="sm" @click="applyFilters">{{ $t('llc.activity.applyFilters') }}</BaseButton>
      <BaseButton variant="ghost" size="sm" v-if="hasActiveFilters" @click="clearFilters">
        {{ $t('llc.activity.clearFilters') }}
      </BaseButton>
    </div>

    <div v-if="isLoading && entries.length === 0" class="state-msg">{{ $t('llc.activity.loading') }}</div>
    <div v-else-if="loadError" class="state-msg state-error">{{ loadError }}</div>
    <ListEmptyState v-else-if="entries.length === 0" icon="history" :title="$t('llc.activity.empty')" data-testid="activity-empty" />

    <ul v-else class="event-list">
      <li v-for="entry in entries" :key="entry.id" class="event-item">
        <span class="actor-badge" :class="`actor-${entry.actor_type}`">{{ actorLabel(entry.actor_type) }}</span>
        <div class="event-body">
          <span class="event-action">{{ entry.action }}</span>
          <span class="event-entity">{{ entry.entity_type }}<span class="event-entity-id" :title="entry.entity_id">#{{ shortId(entry.entity_id) }}</span></span>
          <span v-if="actorName(entry)" class="event-actor-name">· {{ actorName(entry) }}</span>
        </div>
        <time class="event-time" :title="formatDateTime(entry.occurred_at)">{{ timeAgo(entry.occurred_at) }}</time>
      </li>
    </ul>

    <div v-if="entries.length > 0" class="feed-pagination">
      <span class="page-info">{{ $t('llc.activity.pageInfo', { page, total }) }}</span>
      <div class="page-buttons">
        <BaseButton variant="secondary" size="sm" :disabled="page <= 1 || isLoading" @click="goToPage(page - 1)">
          {{ $t('llc.activity.prev') }}
        </BaseButton>
        <BaseButton variant="secondary" size="sm" :disabled="!hasNext || isLoading" @click="goToPage(page + 1)">
          {{ $t('llc.activity.next') }}
        </BaseButton>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseButton, formatRelativeTime } from '@autobot/ui'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { useApiClient } from '@/plugins/api'
import { useEventBus, type LiveEvent } from '@/composables/useEventBus'
import { coalescedRead, whenIdle } from '@/utils/coalescedRead'
import { createLogger } from '@/utils/debugUtils'
import { formatDateTime } from '@/utils/formatHelpers'
import type { components } from '@/types/generated/api'
import { useI18n } from 'vue-i18n'

const props = defineProps<{ companyId?: string }>()

const logger = createLogger('ActivityFeedView')
const api = useApiClient()
const { t, locale } = useI18n()
const live = useEventBus()
const timeAgo = (at: string) => formatRelativeTime(at, { locale: locale.value })

// Fallback cadence, used only while the live connection is down.
const POLL_INTERVAL_MS = 15000
const PAGE_SIZE = 50

// #11367: derive from the generated OpenAPI schema so backend field changes
// surface as type errors instead of silently drifting.
type ActivityEntry = components['schemas']['ActivityLogEntry']
type ActivityResponse = components['schemas']['ActivityLogResponse']

const entries = ref<ActivityEntry[]>([])
const page = ref(1)
const total = ref(0)
const hasNext = ref(false)
const isLoading = ref(false)
const loadError = ref('')
const autoRefresh = ref(true)
const filters = ref({ actor_type: '', entity_type: '', action: '' })
let pollTimer: ReturnType<typeof setInterval> | null = null
// The filters of the rows on screen: an input edited but not applied must not filter live rows.
let appliedFilters = { ...filters.value }
// Live rows that arrived during a fetch, which would otherwise overwrite them.
const arrivedWhileLoading: ActivityEntry[] = []

const hasActiveFilters = computed(
  () => !!(filters.value.actor_type || filters.value.entity_type || filters.value.action),
)

function actorLabel(actorType: ActivityEntry['actor_type']) {
  return t(`llc.activity.actor${actorType.charAt(0).toUpperCase()}${actorType.slice(1)}`)
}

function actorName(entry: ActivityEntry) {
  return entry.actor_agent_id ?? entry.actor_user_id ?? ''
}

function shortId(id: string) {
  return id.length > 8 ? id.slice(0, 8) : id
}

function buildQuery() {
  const params = new URLSearchParams({ page: String(page.value), page_size: String(PAGE_SIZE) })
  if (filters.value.actor_type) params.set('actor_type', filters.value.actor_type)
  if (filters.value.entity_type) params.set('entity_type', filters.value.entity_type)
  if (filters.value.action) params.set('action', filters.value.action)
  return params.toString()
}

async function loadActivity() {
  if (!props.companyId) return
  isLoading.value = true
  loadError.value = ''
  appliedFilters = { ...filters.value }
  try {
    const res = await api.get<ActivityResponse>(
      `/api/llc/companies/${props.companyId}/activity?${buildQuery()}`,
    )
    entries.value = res.items
    total.value = res.total
    hasNext.value = res.has_next
  } catch (err) {
    logger.error('Failed to load activity', err)
    loadError.value = t('llc.activity.loadFailed')
  } finally {
    isLoading.value = false
    arrivedWhileLoading.splice(0).forEach(prependEntry)
  }
}

function matchesFilters(entry: ActivityEntry) {
  const { actor_type, entity_type, action } = appliedFilters
  return (
    (!actor_type || entry.actor_type === actor_type) &&
    (!entity_type || entry.entity_type === entity_type) &&
    (!action || entry.action === action)
  )
}

// A replayed event can be older than everything on a full page; it belongs to a later page.
function isBelowFullPage(entry: ActivityEntry) {
  const oldest = entries.value[PAGE_SIZE - 1]
  return !!oldest && Date.parse(entry.occurred_at) < Date.parse(oldest.occurred_at)
}

function prependEntry(entry: ActivityEntry) {
  if (page.value !== 1 || !matchesFilters(entry) || isBelowFullPage(entry)) return
  if (entries.value.some((shown) => shown.id === entry.id)) return
  entries.value = [entry, ...entries.value].slice(0, PAGE_SIZE)
  total.value += 1
  hasNext.value = total.value > PAGE_SIZE
}

function onLiveEvent(event: LiveEvent) {
  if (!autoRefresh.value || event.event_type !== 'llc:activity_created') return
  // The event carries no state snapshots; the feed shows none.
  const entry = {
    before_state: null,
    after_state: {},
    metadata: null,
    ...(event.payload as Partial<ActivityEntry>),
  } as ActivityEntry
  if (isLoading.value) arrivedWhileLoading.push(entry)
  else prependEntry(entry)
}

async function catchUp() {
  if (autoRefresh.value && page.value === 1) await loadActivity()
}

// resync: rows may be missing, so read again, after a fetch that is already on its way (#24556).
const readMissedRows = coalescedRead(async () => {
  await whenIdle(() => isLoading.value)
  await catchUp()
})

function reload() {
  void loadActivity()
}

function applyFilters() {
  page.value = 1
  void loadActivity()
}

function clearFilters() {
  filters.value = { actor_type: '', entity_type: '', action: '' }
  applyFilters()
}

function goToPage(next: number) {
  if (next < 1) return
  page.value = next
  void loadActivity()
}

function startFallbackPoll() {
  pollTimer = setInterval(() => {
    if (!live.isConnected.value && !isLoading.value) void catchUp()
  }, POLL_INTERVAL_MS)
}

function stopFallbackPoll() {
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = null
}

function toggleAutoRefresh(event: Event) {
  autoRefresh.value = (event.target as HTMLInputElement).checked
  stopFallbackPoll()
  if (!autoRefresh.value) return
  startFallbackPoll()
  void catchUp()
}

// A reconnect may have missed rows: refetch.
watch(
  () => live.isConnected.value,
  (connected) => {
    if (connected) void catchUp()
  },
)

onMounted(() => {
  // useEventBus auto-unsubscribes on unmount. The layout remounts the view on a company switch.
  if (props.companyId) live.subscribe(`company:${props.companyId}`, onLiveEvent, readMissedRows)
  startFallbackPoll()
  void loadActivity()
})
onUnmounted(stopFallbackPoll)
</script>

<style scoped>
/* Ember semantic tokens with fallbacks for non-ember themes. */
.activity-feed {
  padding: 1rem 1.25rem;
}

.feed-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 0.75rem;
}

.view-title {
  font-size: var(--text-xl);
  font-weight: 600;
  color: var(--text-primary);
}

.feed-header-actions {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.poll-toggle {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  font-size: 0.8125rem;
  color: var(--text-secondary);
}

.feed-filters {
  display: flex;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 0.75rem;
  padding: 0.75rem 0;
  margin-bottom: 0.5rem;
  border-bottom: 1px solid var(--border-default);
}

.filter {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--text-muted);
}

.filter input,
.filter select {
  padding: 0.375rem 0.5rem;
  font-size: var(--text-sm);
  font-weight: 400;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
  background: var(--bg-input);
  color: var(--text-primary);
}

.state-msg {
  padding: 1.5rem 0;
  color: var(--text-muted);
}

.state-error {
  color: var(--alert-text);
}

.event-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.event-item {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 0.5rem 0;
  border-bottom: 1px solid var(--border-subtle);
  font-size: var(--text-sm);
}

.actor-badge {
  flex: none;
  min-width: 3.5rem;
  text-align: center;
  padding: 3px 0.5rem;
  font-size: 0.6875rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  border: var(--bw) solid var(--border);
  border-radius: 5px;
  background: var(--surface2);
  color: var(--text);
}

/* The design's actor colours: `.ab` in docs/design/mockups/refined-ui/screens/Activity.dc.html (#24016). */
.actor-agent {
  background: var(--i1t);
}

.actor-user {
  background: var(--i2t);
}

.event-body {
  display: flex;
  align-items: baseline;
  gap: 0.375rem;
  flex-wrap: wrap;
  flex: 1;
  min-width: 0;
}

.event-action {
  font-weight: 600;
  color: var(--text-primary);
}

.event-entity {
  color: var(--text-secondary);
}

.event-entity-id {
  font-family: var(--font-mono, monospace);
  font-size: var(--text-xs);
  color: var(--text-muted);
}

.event-actor-name {
  font-size: var(--text-xs);
  color: var(--text-muted);
}

.event-time {
  flex: none;
  font-size: var(--text-xs);
  color: var(--text-muted);
  white-space: nowrap;
}

.feed-pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 0.75rem;
  margin-top: 0.5rem;
}

.page-info {
  font-size: 0.8125rem;
  color: var(--text-muted);
}

.page-buttons {
  display: flex;
  gap: 0.5rem;
}
</style>
