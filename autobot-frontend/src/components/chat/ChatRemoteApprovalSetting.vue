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
        <option v-for="s in secrets" :key="s.id" :value="s.id">{{ s.name }}</option>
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
    <p v-if="errorKey" role="alert" class="remote-error" data-testid="remote-approval-error">{{ $t(errorKey) }}</p>
  </div>
</template>

<script setup lang="ts">
/**
 * Where this chat session's approvals are also asked in Slack (#23307). The Slack account is chosen from the user's
 * own stored secrets, never typed here; the server verifies it and decides who may answer.
 */
import { computed, onMounted, ref, watch } from 'vue'
import { BaseButton, isHttpError } from '@autobot/ui'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import {
  emptyRemoteApproval,
  remoteApprovalErrorKey,
  type OwnSecret,
  type RemoteApprovalState,
} from './remoteApprovalState'

const props = defineProps<{ sessionId: string }>()
const logger = createLogger('ChatRemoteApprovalSetting')
const ROUTE = '/api/chat/sessions/{session_id}/remote-approval' as const

const state = ref<RemoteApprovalState>(emptyRemoteApproval(props.sessionId))
const secrets = ref<OwnSecret[]>([])
const secretId = ref('')
const channelId = ref('')
const busy = ref(false)
const errorKey = ref('')
const canSave = computed(() => !!secretId.value && !!channelId.value)

async function loadState(): Promise<void> {
  const requested = props.sessionId
  try {
    const res = await ApiClient.call('get', ROUTE, { path: { session_id: requested } })
    if (requested !== props.sessionId) return // the session changed while this was in flight
    state.value = (res?.data ?? emptyRemoteApproval(requested)) as RemoteApprovalState
    errorKey.value = ''
  } catch (err) {
    if (requested !== props.sessionId) return
    logger.error('Failed to load the remote approval target:', err)
    errorKey.value = remoteApprovalErrorKey(err)
  }
}

async function loadSecrets(): Promise<void> {
  try {
    const res = await ApiClient.call('get', '/api/chat/remote-approval/accounts')
    secrets.value = res?.data?.accounts ?? []
  } catch (err) {
    logger.error('Failed to load own accounts:', err)
  }
}

async function save(): Promise<void> {
  await run(async () => {
    const body = { secret_id: secretId.value, channel_id: channelId.value }
    const res = await ApiClient.call('put', ROUTE, { path: { session_id: props.sessionId }, body })
    state.value = res.data as RemoteApprovalState
  })
}

async function clear(): Promise<void> {
  await run(async () => {
    const res = await ApiClient.call('delete', ROUTE, { path: { session_id: props.sessionId } })
    state.value = res.data as RemoteApprovalState
  })
}

async function run(action: () => Promise<void>): Promise<void> {
  busy.value = true
  errorKey.value = ''
  try {
    await action()
  } catch (err) {
    logger.error('Remote approval change failed:', isHttpError(err) ? err.status : err)
    errorKey.value = remoteApprovalErrorKey(err)
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void loadState()
  void loadSecrets()
})
watch(() => props.sessionId, () => {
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
