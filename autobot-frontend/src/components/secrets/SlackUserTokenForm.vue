<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  Slack user token (#23307): the Slack account whose person may answer a chat's approvals in Slack. It is stored
  through the connector-bridged branch of POST /api/secrets/ (connector_id "slack", a bearer credential), so it
  lands in the store the chat settings account picker and the server-side verification read.
-->
<template>
  <BaseCard :title="t('security.secretsManager.slackUserToken.title')" data-testid="slack-user-token">
    <p class="mb-2 text-sm">{{ t('security.secretsManager.slackUserToken.description') }}</p>
    <div class="flex items-center gap-3">
      <BaseInput
        v-model="token"
        type="password"
        autocomplete="off"
        :placeholder="t('security.secretsManager.slackUserToken.placeholder')"
        data-testid="slack-token-input"
      />
      <BaseButton size="sm" :disabled="!valid || busy" data-testid="slack-token-save" @click="save">
        {{ t('security.secretsManager.slackUserToken.save') }}
      </BaseButton>
    </div>
    <BaseAlert v-if="failed" variant="error" :message="t('security.secretsManager.slackUserToken.failed')" />
    <BaseAlert v-else-if="saved" variant="success" :message="t('security.secretsManager.slackUserToken.saved')" />
  </BaseCard>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCard, BaseInput } from '@autobot/ui'
import { secretsApiClient } from '@/utils/SecretsApiClient'
import { createLogger } from '@/utils/debugUtils'

const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const logger = createLogger('SlackUserTokenForm')

/** A classic Slack user token; the server accepts nothing else as an approver identity. */
const USER_TOKEN_PREFIX = 'xoxp-'
const CONNECTOR_ID = 'slack'
const SECRET_NAME = 'slack-user-token'  // pragma: allowlist secret

const token = ref('')
const busy = ref(false)
const failed = ref(false)
const saved = ref(false)
const valid = computed(() => token.value.startsWith(USER_TOKEN_PREFIX) && token.value.length > USER_TOKEN_PREFIX.length)

async function save(): Promise<void> {
  busy.value = true
  failed.value = false
  saved.value = false
  try {
    await secretsApiClient.createSecret({
      name: SECRET_NAME,
      type: 'token',
      scope: 'general',
      connector_id: CONNECTOR_ID,
      auth_type: 'BearerAuth',
      credentials: { token: token.value },
    } as unknown as Parameters<typeof secretsApiClient.createSecret>[0])
    token.value = ''
    saved.value = true
    emit('changed')
  } catch (err) {
    logger.error('Failed to store the Slack user token:', err)
    failed.value = true
  } finally {
    busy.value = false
  }
}
</script>
