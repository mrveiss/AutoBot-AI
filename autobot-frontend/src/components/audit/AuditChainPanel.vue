<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  AuditChainPanel (#22006): loads the state of the audit chain and runs "Verify now" for AuditChainCard.
  Both routes are for a human admin only; the view shows this panel to admins, and the backend stays the gate.
-->
<template>
  <AuditChainCard
    :status="status"
    :loading="loading"
    :unreachable="unreachable"
    :verifying="verifying"
    :verify-error-key="verifyErrorKey"
    @verify="verify"
    @retry="retry"
    @show-entry="emit('show-entry', $event)"
  />
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { isHttpError } from '@autobot/ui'
import AuditChainCard from './AuditChainCard.vue'
import { useAuditApi, type AuditChainStatus } from '@/composables/useAuditApi'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { createLogger } from '@/utils/debugUtils'

// The header Auto-refresh bumps this, as for the other panels that own their data.
const props = defineProps<{ refreshTick?: number }>()
const emit = defineEmits<{ 'show-entry': [seq: number] }>()

const logger = createLogger('AuditChainPanel')
const { getChainStatus, verifyChain } = useAuditApi()
const latest = useLatestRequest()

const status = ref<AuditChainStatus | null>(null)
const loading = ref(false)
const unreachable = ref(false)
const verifying = ref(false)
const verifyErrorKey = ref('')

async function load() {
  if (verifying.value) return // its own answer is newer than anything read now
  const token = latest.begin()
  loading.value = true
  const result = await getChainStatus()
  if (!latest.isCurrent(token)) return
  loading.value = false
  unreachable.value = !result
  if (result) status.value = result
}

// Known refusals map to localised text; the server's own wording (English) is never shown.
function refusalKey(err: unknown): string {
  if (isHttpError(err) && err.status === 403) return 'audit.chain.errors.forbidden'
  if (isHttpError(err) && err.status === 409) return 'audit.chain.errors.alreadyRunning'
  if (isHttpError(err) && err.status === 503) return 'audit.chain.errors.cannotRun'
  return 'audit.chain.errors.noAnswer'
}

async function retry() {
  verifyErrorKey.value = ''
  await load()
}

async function verify() {
  if (verifying.value) return
  latest.begin() // a status read that is still on its way must not replace the answer of this check
  loading.value = false
  verifying.value = true
  verifyErrorKey.value = ''
  try {
    const report = await verifyChain()
    status.value = { last_result: report, head_seq: report.head_seq, head_hash: report.head_hash }
    unreachable.value = false
  } catch (err) {
    verifyErrorKey.value = refusalKey(err)
    logger.error('The audit chain verification gave no result', err)
  } finally {
    verifying.value = false
  }
  if (verifyErrorKey.value) await load() // the server may have stored a result that never reached this page
}

watch(() => props.refreshTick, retry)
onMounted(load)
</script>
