<template>
  <div class="remote-approval" data-testid="remote-approval">
    <label class="remote-label">{{ $t('chat.settings.remoteApproval.label') }}</label>
    <p class="remote-description">{{ $t('chat.settings.remoteApproval.description') }}</p>

    <p v-if="state.registered" data-testid="remote-approval-status">
      {{ $t('chat.settings.remoteApproval.registered', { channel: state.channel_id }) }}
    </p>
    <p v-else-if="state.revoked" role="alert" data-testid="remote-approval-revoked">
      {{ $t('chat.settings.remoteApproval.revoked') }}
    </p>
    <p v-else-if="state.unverified" role="alert" data-testid="remote-approval-unverified">
      {{ $t('chat.settings.remoteApproval.unverified') }}
    </p>
    <p v-else data-testid="remote-approval-status">{{ $t('chat.settings.remoteApproval.none') }}</p>

    <div class="remote-form">
      <select v-model="secretId" class="remote-field" data-testid="remote-approval-secret"
        :aria-label="$t('chat.settings.remoteApproval.accountLabel')">
        <option value="" disabled>{{ $t('chat.settings.remoteApproval.accountPlaceholder') }}</option>
        <option v-for="s in secrets" :key="s.id" :value="s.id">{{ labelOf(s) }}</option>
      </select>
      <input v-model.trim="channelId" type="text" class="remote-field" data-testid="remote-approval-channel"
        :aria-label="$t('chat.settings.remoteApproval.channelLabel')"
        :placeholder="$t('chat.settings.remoteApproval.channelPlaceholder')" />
      <div class="remote-actions">
        <BaseButton size="sm" :disabled="!canSave || busy" data-testid="remote-approval-save" @click="save">
          {{ $t('chat.settings.remoteApproval.save') }}
        </BaseButton>
        <BaseButton v-if="state.registered || state.revoked || state.unverified" size="sm" variant="ghost"
          :disabled="busy" data-testid="remote-approval-clear" @click="clear">
          {{ $t('chat.settings.remoteApproval.clear') }}
        </BaseButton>
      </div>
    </div>
    <p v-if="accountsErrorKey" role="alert" class="remote-error" data-testid="remote-approval-accounts-error">
      {{ $t(accountsErrorKey) }}
      <button type="button" class="underline" data-testid="remote-approval-accounts-retry" @click="loadSecrets">
        {{ $t('chat.settings.remoteApproval.retry') }}
      </button>
    </p>
    <p v-if="errorKey" role="alert" class="remote-error" data-testid="remote-approval-error">{{ $t(errorKey) }}</p>
  </div>
</template>

<script setup lang="ts">
/**
 * Where this chat session's approvals are also asked in Slack (#23307). The Slack account is chosen from the user's
 * own stored secrets, never typed here; the server verifies it and decides who may answer.
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, isHttpError } from '@autobot/ui'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import {
  accountLabel,
  emptyRemoteApproval,
  remoteApprovalErrorKey,
  type OwnSecret,
  type RemoteApprovalState,
} from './remoteApprovalState'

const props = defineProps<{ sessionId: string }>()
const { t } = useI18n()
const logger = createLogger('ChatRemoteApprovalSetting')
const ROUTE = '/api/chat/sessions/{session_id}/remote-approval' as const

const state = ref<RemoteApprovalState>(emptyRemoteApproval(props.sessionId))
const secrets = ref<OwnSecret[]>([])
const secretId = ref('')
const channelId = ref('')
const busy = ref(false)
const errorKey = ref('')
const accountsErrorKey = ref('')
const canSave = computed(() => !!secretId.value && !!channelId.value)

// Bumped by every read start, mutation start and session change: a completion applies only while it is current,
// so a late read never overwrites a save, and nothing from another session lands in this one.
let generation = 0

async function loadState(): Promise<void> {
  const gen = ++generation
  const requested = props.sessionId
  try {
    const res = await ApiClient.call('get', ROUTE, { path: { session_id: requested } })
    if (gen !== generation) return
    state.value = (res?.data ?? emptyRemoteApproval(requested)) as RemoteApprovalState
    errorKey.value = ''
  } catch (err) {
    if (gen !== generation) return
    logger.error('Failed to load the remote approval target:', err)
    errorKey.value = remoteApprovalErrorKey(err)
  }
}

function labelOf(secret: OwnSecret): string {
  return accountLabel(secret, (date) => t('chat.settings.remoteApproval.slackAccountOption', { date }))
}

// Its own counter: only the latest accounts request may apply its result or its failure.
let accountsGeneration = 0

async function loadSecrets(): Promise<void> {
  const gen = ++accountsGeneration
  accountsErrorKey.value = ''
  try {
    const res = await ApiClient.call('get', '/api/chat/remote-approval/accounts')
    if (gen !== accountsGeneration) return
    secrets.value = res?.data?.accounts ?? []
  } catch (err) {
    if (gen !== accountsGeneration) return
    logger.error('Failed to load own accounts:', err)
    accountsErrorKey.value = 'chat.settings.remoteApproval.accountsLoadFailed'
  }
}

async function save(): Promise<void> {
  const body = { secret_id: secretId.value, channel_id: channelId.value }
  await run(() => ApiClient.call('put', ROUTE, { path: { session_id: props.sessionId }, body }))
}

async function clear(): Promise<void> {
  await run(() => ApiClient.call('delete', ROUTE, { path: { session_id: props.sessionId } }))
}

async function run(action: () => Promise<{ data?: unknown }>): Promise<void> {
  const gen = ++generation
  busy.value = true
  errorKey.value = ''
  try {
    const res = await action()
    if (gen === generation) state.value = res.data as RemoteApprovalState
  } catch (err) {
    if (gen !== generation) return
    logger.error('Remote approval change failed:', isHttpError(err) ? err.status : err)
    errorKey.value = remoteApprovalErrorKey(err)
  } finally {
    if (gen === generation) busy.value = false
  }
}

onMounted(() => {
  void loadState()
  void loadSecrets()
})
watch(() => props.sessionId, () => {
  generation++
  busy.value = false
  state.value = emptyRemoteApproval(props.sessionId)
  errorKey.value = ''
  void loadState()
})
</script>

<style scoped>
.remote-label { display: block; font-weight: 500; color: var(--text-primary); margin-bottom: 0.5rem; }
.remote-description { font-size: var(--text-sm); color: var(--text-secondary); margin-bottom: 0.75rem; }
.remote-form { display: flex; flex-direction: column; gap: 0.5rem; margin-top: 0.5rem; }
.remote-field {
  width: 100%; padding: 0.5rem 0.75rem; border: 1px solid var(--border-color);
  border-radius: var(--radius-md); background: var(--bg-secondary); color: var(--text-primary);
  font-size: var(--text-sm);
}
.remote-actions { display: flex; gap: 0.5rem; }
.remote-error { font-size: var(--text-sm); color: var(--color-error, #dc2626); margin-top: 0.5rem; }
</style>
