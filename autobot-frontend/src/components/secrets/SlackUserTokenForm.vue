<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  Slack user token (#23307): the Slack account whose person may answer a chat's approvals in Slack. It is stored
  through the connector-bridged branch of POST /api/secrets/: a per-secret "slack:<uuid>" connector id and a bearer
  credential. The id comes from the shared v4 generator (utils/ChatIdGenerator), which falls back to getRandomValues
  where crypto.randomUUID() is absent (outside secure contexts). So it lands in the store the chat settings account
  picker and the server-side verification read.
  The route is admin-only, so the form is shown to admins; everyone else gets a note.
-->
<template>
  <BaseCard :title="t('security.secretsManager.slackUserToken.title')" data-testid="slack-user-token">
    <p v-if="!userStore.isAdmin" class="text-sm" data-testid="slack-token-admin-note">
      {{ t('security.secretsManager.slackUserToken.adminNote') }}
    </p>
    <template v-else>
      <p class="mb-2 text-sm">{{ t('security.secretsManager.slackUserToken.description') }}</p>
      <div class="flex items-center gap-3">
        <BaseInput
          v-model="token"
          type="password"
          autocomplete="off"
          :placeholder="t('security.secretsManager.slackUserToken.placeholder')"
          :disabled="busy"
          data-testid="slack-token-input"
        />
        <BaseButton size="sm" :disabled="!valid || busy" data-testid="slack-token-save" @click="save">
          {{ t('security.secretsManager.slackUserToken.save') }}
        </BaseButton>
      </div>
      <BaseAlert v-if="failed" variant="error" :message="t('security.secretsManager.slackUserToken.failed')" />
      <BaseAlert v-else-if="saved" variant="success" :message="t('security.secretsManager.slackUserToken.saved')" />
    </template>
  </BaseCard>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { generateChatId as generateUuidV4 } from '@/utils/ChatIdGenerator'
import { BaseAlert, BaseButton, BaseCard, BaseInput, isHttpError } from '@autobot/ui'
import { useUserStore } from '@/stores/useUserStore'
import { secretsApiClient } from '@/utils/SecretsApiClient'
import { createLogger } from '@/utils/debugUtils'

const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const logger = createLogger('SlackUserTokenForm')
const userStore = useUserStore()

/** A classic Slack user token; the server accepts nothing else as an approver identity. */
const USER_TOKEN_PREFIX = 'xoxp-'
/** Each token is filed under its own connector id, so no two share a stored name (one vault copy per token). */
const CONNECTOR_ID_PREFIX = 'slack:'
/** Required by the request but unused on the bridged path, which names the stored secret from its connector id. */
const SECRET_NAME = 'slack-user-token'  // pragma: allowlist secret

const token = ref('')
const busy = ref(false)
const failed = ref(false)
const saved = ref(false)
const valid = computed(() => token.value.startsWith(USER_TOKEN_PREFIX) && token.value.length > USER_TOKEN_PREFIX.length)

async function save(): Promise<void> {
  const submitted = token.value
  busy.value = true
  failed.value = false
  saved.value = false
  try {
    await secretsApiClient.createSecret({
      name: SECRET_NAME,
      type: 'token',
      scope: 'general',
      connector_id: `${CONNECTOR_ID_PREFIX}${generateUuidV4()}`,
      auth_type: 'BearerAuth',
      credentials: { token: submitted },
    } as unknown as Parameters<typeof secretsApiClient.createSecret>[0])
    if (token.value === submitted) token.value = ''
    saved.value = true
    emit('changed')
  } catch (err) {
    logger.error('Failed to store the Slack user token:', isHttpError(err) ? err.status : 'error')
    failed.value = true
  } finally {
    busy.value = false
  }
}
</script>
