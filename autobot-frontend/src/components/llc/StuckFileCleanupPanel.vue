<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div v-if="isAdmin || loadFailed">
    <BaseAlert v-if="statusFailed" variant="error" class="mb-3" data-testid="load-error" :message="$t('llc.approvals.stuckCleanup.loadError')">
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
      v-if="isAdmin && !loadFailed && store.truncated"
      variant="warning"
      class="mb-3"
      :message="$t('llc.approvals.removals.truncated', { limit: PENDING_READ_LIMIT })"
      data-testid="removals-truncated"
    />
    <section v-if="isAdmin && pending.length > 0" class="p-3 mb-3 border rounded-md" data-testid="removal-proposals">
      <p class="font-semibold">{{ $t('llc.approvals.removals.title', { count: pending.length }) }}</p>
      <p class="text-sm text-secondary mb-2">{{ $t('llc.approvals.removals.hint') }}</p>
      <p v-if="loadFailed" id="removal-blocked-reason" class="text-sm text-secondary mb-2">{{ $t('approvals.inbox.blocked') }}</p>
      <ul>
        <li v-for="item in pending" :id="`removal-card-${item.id}`" :key="item.id" data-approval-card tabindex="-1" class="flex flex-wrap items-center gap-3 py-1">
          <ApprovalChangedNotice v-if="versions.changed(item)" class="w-full" :fields="versions.changedFields(item)" @read="details.read(item)" />
          <span class="font-mono">{{ item.title }}</span>
          <span class="flex-1 text-secondary">{{ item.description }}</span>
          <span class="inline-flex flex-wrap items-center gap-2">
            <BaseButton size="sm" :disabled="loadFailed || store.deciding.has(item.id) || versions.changed(item) || !details.wasOpened(item.id) || store.blocked.has(item.id)" :aria-describedby="loadFailed ? 'removal-blocked-reason' : store.blocked.has(item.id) ? `removal-cannot-${item.id}` : openFirst(item) ? `removal-reason-${item.id}` : undefined" @click="decide(item.id, 'approve')">
              {{ $t('llc.approvals.removals.approve') }}
            </BaseButton>
            <ApprovalOpenFirst v-if="openFirst(item)" :id="`removal-reason-${item.id}`" :card-id="`removal-card-${item.id}`" @open="details.show(item.id)" />
          </span>
          <BaseButton size="sm" :disabled="loadFailed || store.deciding.has(item.id) || versions.changed(item)" :aria-describedby="loadFailed ? 'removal-blocked-reason' : undefined" @click="decide(item.id, 'reject')">
            {{ $t('llc.approvals.removals.reject') }}
          </BaseButton>
          <ApprovalBlockedNotice v-if="store.blocked.has(item.id)" :id="`removal-cannot-${item.id}`" class="w-full" :reason="store.blocked.get(item.id)!" />
          <p v-if="item.removes_data === true" class="w-full text-sm" data-testid="removal-permanent">{{ $t('llc.approvals.removals.permanent') }}</p>
          <ApprovalDetails
            class="w-full"
            :open="details.isOpen(item)"
            :content="{ approval_type: item.approval_type, risk_tier: item.risk_tier, context: item.context }"
            :comments="item.comments"
            @toggle="details.toggle(item.id)"
          />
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
 * rejected, refused or stuck. Removing one takes a person: the pending destructive-action requests
 * (non-company approvals, from the shared approvals store, so a live event brings a new one in, #20988)
 * are approved or rejected here, and a file stuck after repeated refusals can be proposed again (#20234).
 * Not every such request removes something; only one that does says so (#24661).
 * A decision names the version of the proposal that was read (#23882).
 */
import { BaseAlert, BaseButton, formatBytes, isHttpError } from '@autobot/ui'
import { computed, ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import ApprovalBlockedNotice from '@/components/approvals/ApprovalBlockedNotice.vue'
import ApprovalChangedNotice from '@/components/approvals/ApprovalChangedNotice.vue'
import ApprovalDetails from '@/components/approvals/ApprovalDetails.vue'
import ApprovalOpenFirst from '@/components/approvals/ApprovalOpenFirst.vue'
import { useApiClient } from '@/plugins/api'
import { focusCard, useApprovalDetails, useApprovalVersions, useReloadNotice } from '@/composables/useApprovalVersions'
import { PENDING_READ_LIMIT, useApprovalGatesStore, type ApprovalVerb } from '@/stores/useApprovalGatesStore'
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

const logger = createLogger('StuckFileCleanupPanel')
const api = useApiClient()
const { t } = useI18n()
const { showToast } = useNotificationBus()
const store = useApprovalGatesStore()
const isAdmin = ref(false)
const statusFailed = ref(false)
const status = ref<CleanupStatus | null>(null)
const loadFailed = computed(() => statusFailed.value || (isAdmin.value && store.loadFailed))
// After a failed read the rows stay readable and none can be decided: they may be decided already.
const pending = computed(() => store.pending.filter((row) => row.approval_type === 'destructive_action'))
const resetting = ref(new Set<string>())

const versions = useApprovalVersions(() => pending.value)
// Every row here is destructive, so each is approved only after its details were opened.
const details = useApprovalDetails(versions, (id) => void store.checkRunnable(id))
const { needReload, reloadNeeded } = useReloadNotice(() => pending.value)

/** Approve waits only for the details to be opened; any other reason to wait is said elsewhere. */
const openFirst = (item: (typeof pending.value)[number]) => !loadFailed.value && !versions.changed(item) && !details.wasOpened(item.id) && !store.blocked.has(item.id)

/** 401/403 mean the caller is not an admin: the panel hides. Any other failure is shown with a Retry. */
function isNotAdmin(err: unknown): boolean {
  return isHttpError(err) && (err.status === 401 || err.status === 403)
}

/** The stuck files. False when there is nothing more to load: refused, or failed and shown. */
async function loadStatus(): Promise<boolean> {
  try {
    const current: CleanupStatus = await api.get('/api/conversation-files/cleanup/status')
    status.value = current
    statusFailed.value = false
    isAdmin.value = true
    return true
  } catch (err) {
    if (isNotAdmin(err)) {
      logger.debug('Cleanup status refused, panel hidden', err)
      isAdmin.value = false
      statusFailed.value = false
    } else {
      logger.error('Cleanup status failed to load', err)
      status.value = null // figures from an earlier load are not shown as current ones
      statusFailed.value = true
    }
    return false
  }
}

/** `start` reads the list and keeps it current; it is safe to call again. */
async function load() {
  if (await loadStatus()) await store.start()
}

async function decide(id: string, verb: ApprovalVerb) {
  const outcome = await store.decide(id, verb, versions.versionOf(id))
  if (outcome === 'changed' || outcome === 'blocked') await focusCard(`removal-card-${id}`)
  else if (outcome === 'reload') needReload(id)
  else if (outcome === 'failed') showToast(t('llc.approvals.removals.decideError'), 'error')
  else {
    if (outcome === 'settled') showToast(t('approvals.version.settled'), 'warning')
    await loadStatus() // the store has read the list again; the stuck files may have changed with it
  }
}

function track(id: string, on: boolean) {
  const next = new Set(resetting.value)
  if (on) next.add(id)
  else next.delete(id)
  resetting.value = next
}

async function reset(fileId: string) {
  track(fileId, true)
  try {
    await api.post(`/api/conversation-files/cleanup/${fileId}/reset`, {})
    showToast(t('llc.approvals.stuckCleanup.resetDone'), 'success')
    await load()
  } catch (err) {
    logger.error('Reset failed', err)
    showToast(t('llc.approvals.stuckCleanup.resetError'), 'error')
  } finally {
    track(fileId, false)
  }
}

onMounted(load)
</script>
