<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div v-if="isAdmin || loadFailed">
    <BaseAlert v-if="loadFailed" variant="error" class="mb-3" data-testid="load-error" :message="$t('llc.approvals.stuckCleanup.loadError')">
      <template #actions>
        <BaseButton size="sm" @click="load">{{ $t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>
    <BaseAlert v-if="reloadNeeded" variant="warning" class="mb-3" :message="$t('approvals.version.reload')" data-testid="approval-reload" />
    <section v-if="status" class="p-3 mb-3 border rounded-md" data-testid="deleted-on-disk">
      <template v-if="status.pending_cleanup_files > 0">
        <p class="font-semibold">
          {{
            $t(
              'llc.approvals.deletedOnDisk.count',
              { count: status.pending_cleanup_files, size: formatBytes(status.pending_cleanup_bytes) },
              status.pending_cleanup_files,
            )
          }}
        </p>
        <p class="text-sm text-secondary">{{ $t('llc.approvals.deletedOnDisk.hint') }}</p>
        <p v-if="status.stuck_cleanup_files > 0" class="text-sm text-secondary">
          {{ $t('llc.approvals.deletedOnDisk.stuckIncluded') }}
        </p>
      </template>
      <p v-else class="text-sm text-secondary">{{ $t('llc.approvals.deletedOnDisk.none') }}</p>
    </section>
    <BaseAlert
      v-if="truncated"
      variant="warning"
      class="mb-3"
      :message="$t('llc.approvals.removals.truncated', { limit: PAGE_SIZE * MAX_PAGES })"
      data-testid="removals-truncated"
    />
    <section v-if="pending.length > 0" class="p-3 mb-3 border rounded-md" data-testid="removal-proposals">
      <p class="font-semibold">{{ $t('llc.approvals.removals.title', { count: pending.length }) }}</p>
      <p class="text-sm text-secondary mb-2">{{ $t('llc.approvals.removals.hint') }}</p>
      <ul>
        <li v-for="item in pending" :id="`removal-card-${item.id}`" :key="item.id" data-approval-card tabindex="-1" class="flex flex-wrap items-center gap-3 py-1">
          <ApprovalChangedNotice v-if="versions.changed(item)" class="w-full" :fields="versions.changedFields(item)" @read="details.read(item)" />
          <span class="font-mono">{{ item.title }}</span>
          <span class="flex-1 text-secondary">{{ item.description }}</span>
          <BaseButton size="sm" :disabled="deciding.has(item.id) || versions.changed(item) || !details.wasOpened(item.id)" :aria-describedby="details.wasOpened(item.id) ? undefined : `removal-reason-${item.id}`" @click="decide(item.id, 'approve')">
            {{ $t('llc.approvals.removals.approve') }}
          </BaseButton>
          <BaseButton size="sm" :disabled="deciding.has(item.id) || versions.changed(item)" @click="decide(item.id, 'reject')">
            {{ $t('llc.approvals.removals.reject') }}
          </BaseButton>
          <ApprovalDetails
            class="w-full"
            :open="details.isOpen(item)"
            :content="{ approval_type: item.approval_type, risk_tier: item.risk_tier, context: item.context }"
            @toggle="details.toggle(item.id)"
          />
          <p v-if="!details.wasOpened(item.id)" :id="`removal-reason-${item.id}`" class="w-full text-sm text-secondary">{{ $t('approvals.details.openToApprove') }}</p>
        </li>
      </ul>
    </section>
    <section v-if="status && status.stuck_cleanup_files > 0" class="p-3 mb-3 border rounded-md" data-testid="stuck-files">
      <p class="font-semibold">
        {{ $t('llc.approvals.stuckCleanup.title', { count: status.stuck_cleanup_files, size: formatBytes(status.stuck_cleanup_bytes) }) }}
      </p>
      <p class="text-sm text-secondary mb-2">{{ $t('llc.approvals.stuckCleanup.hint') }}</p>
      <ul>
        <li v-for="file in status.stuck_cleanup" :key="file.file_id" class="flex items-center gap-3 py-1">
          <span class="font-mono">{{ file.file_id }}</span>
          <span class="flex-1 text-secondary">{{ file.last_reason }} ({{ file.failed_attempts }})</span>
          <BaseButton size="sm" :disabled="resetting.has(file.file_id)" @click="reset(file.file_id)">
            {{ $t('llc.approvals.stuckCleanup.reset') }}
          </BaseButton>
        </li>
      </ul>
    </section>
  </div>
</template>

<script setup lang="ts">
/**
 * Admin-only. Says how many deleted files, and how many bytes, are still on disk (#20487): due or not,
 * rejected, refused or stuck. Removing one takes a person: the pending destructive-action proposals
 * (non-company approvals, `GET /api/approval-gates/pending`) are approved or rejected here through the
 * existing approval-gate routes, and a file stuck after repeated refusals can be proposed again (#20234).
 * A decision names the version of the proposal that was read (#23882).
 */
import { BaseAlert, BaseButton, formatBytes, isHttpError } from '@autobot/ui'
import { ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import ApprovalChangedNotice from '@/components/approvals/ApprovalChangedNotice.vue'
import ApprovalDetails from '@/components/approvals/ApprovalDetails.vue'
import { useApiClient } from '@/plugins/api'
import { focusCard, useApprovalDetails, useApprovalVersions, useReloadNotice } from '@/composables/useApprovalVersions'
import type { PendingApproval } from '@/stores/useApprovalGatesStore'
import { readDecisionFailure, versionBody } from '@/utils/approvalVersion'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { createLogger } from '@/utils/debugUtils'

interface StuckFile { file_id: string; file_size: number; failed_attempts: number; last_reason: string }
interface CleanupStatus {
  pending_cleanup_files: number
  pending_cleanup_bytes: number
  stuck_cleanup_files: number
  stuck_cleanup_bytes: number
  stuck_cleanup: StuckFile[]
}

// The removal proposals have no source or risk tier to filter by, so all pages are read, up to a bound.
const PAGE_SIZE = 1000 // the route's maximum
const MAX_PAGES = 5

const logger = createLogger('StuckFileCleanupPanel')
const api = useApiClient()
const { t } = useI18n()
const { showToast } = useNotificationBus()
const isAdmin = ref(false)
const loadFailed = ref(false)
const status = ref<CleanupStatus | null>(null)
const pending = ref<PendingApproval[]>([])
const truncated = ref(false)
const resetting = ref(new Set<string>())
const deciding = ref(new Set<string>())

const versions = useApprovalVersions(() => pending.value)
// Every row here is destructive, so each is approved only after its details were opened.
const details = useApprovalDetails(versions)
const { needReload, reloadNeeded } = useReloadNotice(() => pending.value)

/** 401/403 mean the caller is not an admin: the panel hides. Any other failure is shown with a Retry. */
function isNotAdmin(err: unknown): boolean {
  return isHttpError(err) && (err.status === 401 || err.status === 403)
}

/** Every pending approval, page by page; `more` is true when the bound was reached. */
async function readPending(): Promise<{ rows: PendingApproval[]; more: boolean }> {
  const byId = new Map<string, PendingApproval>() // a new arrival shifts the pages and repeats a row
  for (let page = 0; page < MAX_PAGES; page++) {
    const query = `limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`
    const rows: PendingApproval[] = await api.get(`/api/approval-gates/pending?${query}`)
    rows.forEach((row) => byId.set(row.id, row))
    if (rows.length < PAGE_SIZE) return { rows: [...byId.values()], more: false }
  }
  return { rows: [...byId.values()], more: true }
}

/** After a failed load nothing from an earlier one stays on screen as current, or decidable. */
function forget() {
  status.value = null
  pending.value = []
  truncated.value = false
}

async function load() {
  loadFailed.value = false
  try {
    const current: CleanupStatus = await api.get('/api/conversation-files/cleanup/status')
    status.value = current
    isAdmin.value = true
  } catch (err) {
    if (isNotAdmin(err)) {
      logger.debug('Cleanup status refused, panel hidden', err)
      isAdmin.value = false
      return
    }
    logger.error('Cleanup status failed to load', err)
    forget()
    loadFailed.value = true
    return
  }
  try {
    const { rows, more } = await readPending()
    pending.value = rows.filter((row) => row.approval_type === 'destructive_action')
    truncated.value = more
  } catch (err) {
    if (isNotAdmin(err)) {
      isAdmin.value = false
      return
    }
    logger.error('Failed to load pending removal proposals', err)
    pending.value = []
    truncated.value = false
    loadFailed.value = true
  }
}

function track(set: typeof resetting, id: string, on: boolean) {
  const next = new Set(set.value)
  if (on) next.add(id)
  else next.delete(id)
  set.value = next
}

async function decide(id: string, verb: 'approve' | 'reject') {
  track(deciding, id, true)
  try {
    await api.post(`/api/approval-gates/${id}/${verb}`, versionBody(versions.versionOf(id)))
    await load()
  } catch (err) {
    logger.error('Decision failed', err)
    await onRefusal(id, err)
  } finally {
    track(deciding, id, false)
  }
}

async function onRefusal(id: string, err: unknown) {
  const failure = readDecisionFailure<PendingApproval>(err)
  if (failure.outcome === 'changed') {
    pending.value = pending.value.map((row) => (row.id === id ? failure.current : row))
    await focusCard(`removal-card-${id}`)
  } else if (failure.outcome === 'reload') needReload(id)
  else if (failure.outcome === 'settled') {
    showToast(t('approvals.version.settled'), 'warning')
    await load()
  } else showToast(t('llc.approvals.removals.decideError'), 'error')
}

async function reset(fileId: string) {
  track(resetting, fileId, true)
  try {
    await api.post(`/api/conversation-files/cleanup/${fileId}/reset`, {})
    showToast(t('llc.approvals.stuckCleanup.resetDone'), 'success')
    await load()
  } catch (err) {
    logger.error('Reset failed', err)
    showToast(t('llc.approvals.stuckCleanup.resetError'), 'error')
  } finally {
    track(resetting, fileId, false)
  }
}

onMounted(load)
</script>
