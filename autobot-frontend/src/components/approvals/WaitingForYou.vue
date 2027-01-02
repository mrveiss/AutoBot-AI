<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  WaitingForYou — what is waiting for the signed-in person to decide, whatever page started it
  (#20917). The rows come from the approvals store and each is one ApprovalEnvelope, the frame
  every approval surface shares. destructive_action requests stay with the cleanup
  panel, which shows them with the files they concern. A decision names the version that was read, and
  a row that changed on screen waits until the person says they have read it (#23882).
  After a failed read the rows stay readable and none can be decided until a read succeeds (#20487).
-->
<script setup lang="ts">
import { BaseAlert, BaseButton } from '@autobot/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ApprovalBlockedNotice from '@/components/approvals/ApprovalBlockedNotice.vue'
import ApprovalChangedNotice from '@/components/approvals/ApprovalChangedNotice.vue'
import ApprovalDetails from '@/components/approvals/ApprovalDetails.vue'
import ApprovalEnvelope from '@/components/approvals/ApprovalEnvelope.vue'
import ApprovalOpenFirst from '@/components/approvals/ApprovalOpenFirst.vue'
import { focusCard, useApprovalDetails, useApprovalVersions, useReloadNotice } from '@/composables/useApprovalVersions'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { PENDING_READ_LIMIT, useApprovalGatesStore, type ApprovalVerb } from '@/stores/useApprovalGatesStore'
import { needsDetails } from '@/utils/approvalVersion'

const { t } = useI18n()
const store = useApprovalGatesStore()
const rows = computed(() => store.pending.filter((row) => row.approval_type !== 'destructive_action'))
const versions = useApprovalVersions(() => rows.value)
const details = useApprovalDetails(versions, (id) => void store.checkRunnable(id))
const approveBlocked = (row: (typeof rows.value)[number]) => needsDetails(row.approval_type, row.context) && !details.wasOpened(row.id)
const openFirst = (row: (typeof rows.value)[number]) => !store.loadFailed && !versions.changed(row) && approveBlocked(row) && !store.blocked.has(row.id)
const describedBy = (row: (typeof rows.value)[number]) => {
  if (store.blocked.has(row.id)) return `waiting-cannot-${row.id}`
  return openFirst(row) ? `waiting-reason-${row.id}` : undefined
}
const { showToast } = useNotificationBus()
const { needReload, reloadNeeded } = useReloadNotice(() => rows.value)

async function decide(id: string, verb: ApprovalVerb): Promise<void> {
  const outcome = await store.decide(id, verb, versions.versionOf(id))
  if (outcome === 'changed' || outcome === 'blocked') await focusCard(`waiting-card-${id}`)
  else if (outcome === 'reload') needReload(id)
  else if (outcome === 'settled') showToast(t('approvals.version.settled'), 'warning')
  else if (outcome === 'failed') showToast(t('llcBrowser.approvals.decideError'), 'error')
}

function command(row: (typeof rows.value)[number]): string | null {
  const value = row.context?.command
  return typeof value === 'string' ? value : null
}
</script>

<template>
  <section v-if="rows.length > 0 || store.truncated || store.loadFailed" class="space-y-3 mb-6" data-testid="waiting-for-you">
    <h3 class="text-lg font-semibold text-autobot-text-primary">{{ t('approvals.inbox.waitingForYou') }}</h3>
    <BaseAlert v-if="store.loadFailed" variant="error" :message="t('approvals.inbox.loadFailed')" data-testid="waiting-load-error">
      <template #actions>
        <BaseButton size="sm" @click="store.load()">{{ t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>
    <p v-if="store.loadFailed && rows.length > 0" id="waiting-blocked-reason" class="text-sm text-autobot-text-secondary">
      {{ t('approvals.inbox.blocked') }}
    </p>
    <BaseAlert v-if="reloadNeeded" variant="warning" :message="t('approvals.version.reload')" data-testid="approval-reload" />
    <BaseAlert
      v-if="store.truncated"
      variant="warning"
      :message="t('approvals.inbox.truncated', { limit: PENDING_READ_LIMIT })"
      data-testid="approvals-truncated"
    />
    <ApprovalEnvelope
      v-for="row in rows"
      :key="row.id"
      :title="row.title"
      :risk="row.risk_tier ?? undefined"
      :deciding="store.deciding.has(row.id) || versions.changed(row)"
      :approve-blocked="approveBlocked(row) || store.blocked.has(row.id)"
      :approve-describedby="describedBy(row)"
      :blocked-describedby="store.loadFailed ? 'waiting-blocked-reason' : undefined"
      :id="`waiting-card-${row.id}`"
      data-approval-card
      tabindex="-1"
      :reject-label="row.source === 'workflow_step' ? t('approvals.inbox.skipStep') : undefined"
      @approve="decide(row.id, 'approve')"
      @reject="decide(row.id, 'reject')"
    >
      <template #beside-approve>
        <ApprovalOpenFirst v-if="openFirst(row)" :id="`waiting-reason-${row.id}`" :card-id="`waiting-card-${row.id}`" @open="details.show(row.id)" />
      </template>
      <ApprovalChangedNotice v-if="versions.changed(row)" class="mb-2" :fields="versions.changedFields(row)" @read="details.read(row)" />
      <ApprovalBlockedNotice v-if="store.blocked.has(row.id)" :id="`waiting-cannot-${row.id}`" class="mb-2" :reason="store.blocked.get(row.id)!" />
      <p v-if="row.description" class="text-autobot-text-secondary">{{ row.description }}</p>
      <code v-if="command(row)" class="block mt-2 text-sm text-autobot-text-primary">{{ command(row) }}</code>
      <ApprovalDetails
        class="mt-2"
        :open="details.isOpen(row)"
        :content="{ approval_type: row.approval_type, risk_tier: row.risk_tier, context: row.context }"
        :comments="row.comments"
        @toggle="details.toggle(row.id)"
      />
    </ApprovalEnvelope>
  </section>
</template>
