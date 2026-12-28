<template>
  <div data-testid="remote-approval">
    <label class="block font-medium text-autobot-text-primary mb-2">{{ $t('chat.settings.remoteApproval.label') }}</label>
    <p class="text-sm text-autobot-text-secondary mb-3">{{ $t('chat.settings.remoteApproval.description') }}</p>

    <p v-if="!stateKnown && !loading" role="alert" data-testid="remote-approval-unknown">
      {{ $t('chat.settings.remoteApproval.unknown') }}
      <button type="button" class="underline" data-testid="remote-approval-retry" @click="loadState">
        {{ $t('chat.settings.remoteApproval.retry') }}
      </button>
    </p>
    <p v-else-if="state.registered" data-testid="remote-approval-status">
      {{ $t('chat.settings.remoteApproval.registered') }}
    </p>
    <p v-else-if="state.revoked" role="alert" data-testid="remote-approval-revoked">
      {{ $t('chat.settings.remoteApproval.revoked') }}
    </p>
    <p v-else-if="state.unverified" role="alert" data-testid="remote-approval-unverified">
      {{ $t('chat.settings.remoteApproval.unverified') }}
    </p>
    <p v-else-if="stateKnown" data-testid="remote-approval-status">{{ $t('chat.settings.remoteApproval.none') }}</p>

    <div class="flex flex-col gap-2 mt-2">
      <select v-model="secretId" class="w-full px-3 py-2 border border-autobot-border rounded-md text-sm bg-autobot-bg-secondary text-autobot-text-primary" data-testid="remote-approval-secret"
        :aria-label="$t('chat.settings.remoteApproval.accountLabel')">
        <option value="" disabled>{{ $t('chat.settings.remoteApproval.accountPlaceholder') }}</option>
        <option v-for="s in secrets" :key="s.id" :value="s.id">{{ labelOf(s) }}</option>
      </select>
      <div class="flex gap-2">
        <BaseButton size="sm" :disabled="!canSave || busy || loading" data-testid="remote-approval-save" @click="save">
          {{ $t('chat.settings.remoteApproval.save') }}
        </BaseButton>
        <BaseButton v-if="state.registered || state.revoked || state.unverified" size="sm" variant="ghost"
          :disabled="busy || loading" data-testid="remote-approval-clear" @click="clear">
          {{ $t('chat.settings.remoteApproval.clear') }}
        </BaseButton>
      </div>
    </div>
    <p v-if="accountsErrorKey" role="alert" class="text-sm text-autobot-error mt-2" data-testid="remote-approval-accounts-error">
      {{ $t(accountsErrorKey) }}
      <button type="button" class="underline" data-testid="remote-approval-accounts-retry" @click="loadSecrets">
        {{ $t('chat.settings.remoteApproval.retry') }}
      </button>
    </p>
    <p v-if="errorKey" role="alert" class="text-sm text-autobot-error mt-2" data-testid="remote-approval-error">{{ $t(errorKey) }}</p>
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
const busy = ref(false)
// True until the session's target read settles: a mutation started earlier would supersede the only read,
// and a refused one would then leave the empty placeholder state on screen.
const loading = ref(true)
// True only once a read or a change for this session succeeded: a failed read is "unknown", never "no target".
const stateKnown = ref(false)
const errorKey = ref('')
const accountsErrorKey = ref('')
const canSave = computed(() => !!secretId.value)

// Bumped by every read start, mutation start and session change: a completion applies only while it is current,
// so a late read never overwrites a save, and nothing from another session lands in this one.
let generation = 0

async function loadState(): Promise<void> {
  const gen = ++generation
  const requested = props.sessionId
  loading.value = true
  try {
    const res = await ApiClient.call('get', ROUTE, { path: { session_id: requested } })
    if (gen !== generation) return
    state.value = (res?.data ?? emptyRemoteApproval(requested)) as RemoteApprovalState
    stateKnown.value = true
    errorKey.value = ''
  } catch (err) {
    if (gen !== generation) return
    logger.error('Failed to load the remote approval target:', err)
    // With nothing known yet the "unknown" alert says it; a refresh that fails after a good read uses the error line.
    if (stateKnown.value) errorKey.value = remoteApprovalErrorKey(err)
  } finally {
    if (gen === generation) loading.value = false
  }
}

function labelOf(secret: OwnSecret): string {
  return accountLabel(secret, (date, id) =>
    date
      ? t('chat.settings.remoteApproval.slackAccountOption', { date, id })
      : t('chat.settings.remoteApproval.slackAccountOptionUndated', { id }),
  )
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
  const body = { secret_id: secretId.value }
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
    if (gen !== generation) return
    state.value = res.data as RemoteApprovalState
    stateKnown.value = true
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
  stateKnown.value = false
  secretId.value = '' // an account is chosen per session: never carry the previous session's choice into Save
  errorKey.value = ''
  void loadState()
})
</script>
