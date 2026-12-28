<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div v-if="isAdmin || loadFailed">
    <BaseAlert v-if="loadFailed" variant="error" class="mb-3" data-testid="load-error" :message="$t('llc.approvals.stuckCleanup.loadError')">
      <template #actions>
        <BaseButton size="sm" @click="retry">{{ $t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>
    <BaseAlert v-if="reloadNeeded" variant="warning" class="mb-3" :message="$t('approvals.version.reload')" data-testid="approval-reload" />
    <p v-if="status && status.pending_cleanup_files > 0" class="mb-3 text-sm text-secondary" data-testid="cleanup-waiting">
      {{ $t('llc.approvals.stuckCleanup.waiting', { count: status.pending_cleanup_files, size: formatBytes(status.pending_cleanup_bytes) }, status.pending_cleanup_files) }}
    </p>
    <section v-if="isAdmin && pending.length > 0" class="p-3 mb-3 border rounded-md" data-testid="removal-proposals">
      <p class="font-semibold">{{ $t('llc.approvals.removals.title', { count: pending.length }) }}</p>
      <p class="text-sm text-secondary mb-2">{{ $t('llc.approvals.removals.hint') }}</p>
      <ul>
        <li v-for="item in pending" :id="`removal-card-${item.id}`" :key="item.id" data-approval-card tabindex="-1" class="flex flex-wrap items-center gap-3 py-1">
          <ApprovalChangedNotice v-if="versions.changed(item)" class="w-full" :fields="versions.changedFields(item)" @read="details.read(item)" />
          <span class="font-mono">{{ item.title }}</span>
          <span class="flex-1 text-secondary">{{ item.description }}</span>
          <BaseButton size="sm" :disabled="store.deciding.has(item.id) || versions.changed(item) || !details.wasOpened(item.id)" :aria-describedby="details.wasOpened(item.id) ? undefined : `removal-reason-${item.id}`" @click="decide(item.id, 'approve')">
            {{ $t('llc.approvals.removals.approve') }}
          </BaseButton>
          <BaseButton size="sm" :disabled="store.deciding.has(item.id) || versions.changed(item)" @click="decide(item.id, 'reject')">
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
 * Admin-only. Deleted conversation files wait for a person: the pending destructive-action proposals
 * are approved or rejected here, and a file stuck after repeated refusals can be proposed again (#20234).
 * The proposals are rows of the approvals store, which reads the list again on every live event (#20988).
 * Above both: how many deleted files still take up space, proposed or not, the stuck ones included (#20487).
 * A decision names the version of the proposal that was read (#23882).
 */
import { BaseAlert, BaseButton, formatBytes, isHttpError } from '@autobot/ui'
import { computed, ref, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import ApprovalChangedNotice from '@/components/approvals/ApprovalChangedNotice.vue'
import ApprovalDetails from '@/components/approvals/ApprovalDetails.vue'
import { useApiClient } from '@/plugins/api'
import { focusCard, useApprovalDetails, useApprovalVersions, useReloadNotice } from '@/composables/useApprovalVersions'
import { useApprovalGatesStore, type ApprovalVerb } from '@/stores/useApprovalGatesStore'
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
const resetting = ref(new Set<string>())

const pending = computed(() => store.pending.filter((row) => row.approval_type === 'destructive_action'))
/** The proposals count only for an admin; anyone else does not see this panel. */
const loadFailed = computed(() => statusFailed.value || (isAdmin.value && store.loadFailed))
const versions = useApprovalVersions(() => pending.value)
// Every row here is destructive, so each is approved only after its details were opened.
const details = useApprovalDetails(versions)
const { needReload, reloadNeeded } = useReloadNotice(() => pending.value)

/** 401/403 mean the caller is not an admin: the panel hides. Any other failure is shown with a Retry. */
async function loadStatus(): Promise<void> {
  statusFailed.value = false
  try {
    const current: CleanupStatus = await api.get('/api/conversation-files/cleanup/status')
    status.value = current
    isAdmin.value = true
  } catch (err) {
    if (isHttpError(err) && (err.status === 401 || err.status === 403)) {
      logger.debug('Cleanup status refused, panel hidden', err)
      isAdmin.value = false
      return
    }
    logger.error('Cleanup status failed to load', err)
    statusFailed.value = true
  }
}

async function retry(): Promise<void> {
  await Promise.all([loadStatus(), store.loadFailed ? store.load() : undefined])
}

async function decide(id: string, verb: ApprovalVerb): Promise<void> {
  const outcome = await store.decide(id, verb, versions.versionOf(id))
  if (outcome === 'changed') await focusCard(`removal-card-${id}`)
  else if (outcome === 'reload') needReload(id)
  else if (outcome === 'failed') showToast(t('llc.approvals.removals.decideError'), 'error')
  else if (outcome === 'settled') showToast(t('approvals.version.settled'), 'warning')
}

/** A proposal that came or went, here or elsewhere, changes the counts too. */
watch(() => pending.value.map((row) => row.id).join(), () => {
  if (isAdmin.value) void loadStatus()
})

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
    await loadStatus()
  } catch (err) {
    logger.error('Reset failed', err)
    showToast(t('llc.approvals.stuckCleanup.resetError'), 'error')
  } finally {
    track(fileId, false)
  }
}

/** The list is read on every visit as well: an event that came while the connection was down is lost. */
onMounted(() => { void Promise.all([loadStatus(), store.load()]) })
</script>
