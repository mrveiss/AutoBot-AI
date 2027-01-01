<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  TelegramSettings: the installation's one Telegram bot and how its messages arrive (#19010). Moved from the main
  app's preferences (#17813).
-->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, BaseInput, createLogger } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useTelegramBotApi, type IngestMode, type TelegramConfigInput } from '@/composables/useTelegramBotApi'

const NS = 'settings.telegramBot'
const logger = createLogger('TelegramSettings')
const { t } = useI18n()
const api = useTelegramBotApi()

const botToken = ref('')
const webhookUrl = ref('')
const ingestMode = ref<IngestMode>('webhook')
const activeMode = ref<IngestMode>('webhook')
const currentWebhookUrl = ref<string | null>(null)
const showToken = ref(false)
const saving = ref(false)
/** null until the server has answered: an unread state is not "not configured". */
const configured = ref<boolean | null>(null)
const loadError = ref('')
const saveError = ref('')

async function load(): Promise<void> {
  loadError.value = ''
  try {
    const data = await api.getConfig()
    configured.value = data.status === 'configured'
    currentWebhookUrl.value = data.webhook_url ?? null
    activeMode.value = data.ingest_mode ?? 'webhook'
    ingestMode.value = activeMode.value
    if (data.webhook_url) webhookUrl.value = new URL(data.webhook_url).origin
  } catch (err) {
    loadError.value = autobotApiErrorMessage(err, t(`${NS}.loadFailed`))
    logger.error('Failed to load the Telegram configuration', err)
  }
}

function payload(): TelegramConfigInput {
  const input: TelegramConfigInput = { bot_token: botToken.value, ingest_mode: ingestMode.value }
  if (ingestMode.value === 'webhook' && webhookUrl.value) {
    input.webhook_url = `${webhookUrl.value.replace(/\/$/, '')}/api/telegram/webhook`
  }
  return input
}

async function save(): Promise<void> {
  if (!botToken.value) return
  saving.value = true
  saveError.value = ''
  try {
    const data = await api.saveConfig(payload())
    configured.value = data.status === 'success'
    loadError.value = ''
    currentWebhookUrl.value = data.webhook_url ?? null
    activeMode.value = data.ingest_mode ?? ingestMode.value
    botToken.value = ''
  } catch (err) {
    saveError.value = autobotApiErrorMessage(err, t(`${NS}.saveFailed`))
    logger.error('Failed to configure the Telegram bot', err)
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-4">
    <div>
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.telegramBot.title') }}</h2>
      <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.telegramBot.subtitle') }}</p>
    </div>

    <BaseAlert v-if="loadError" variant="error" :message="loadError" data-testid="telegram-load-failed" />
    <BaseBadge v-if="configured !== null" :variant="configured ? 'success' : 'neutral'" data-testid="telegram-status">
      {{ $t(configured ? 'settings.telegramBot.statusConfigured' : 'settings.telegramBot.statusNotConfigured') }}
    </BaseBadge>

    <BaseCard>
      <form class="space-y-4" data-testid="telegram-form" @submit.prevent="save">
        <div class="flex items-end gap-2">
          <BaseInput
            v-model="botToken"
            class="flex-1"
            name="botToken"
            autocomplete="off"
            :type="showToken ? 'text' : 'password'"
            :label="$t('settings.telegramBot.tokenLabel')"
            :placeholder="$t('settings.telegramBot.tokenPlaceholder')"
            :helper-text="$t('settings.telegramBot.tokenHint')"
          />
          <BaseButton size="sm" variant="secondary" type="button" @click="showToken = !showToken">
            {{ $t(showToken ? 'settings.telegramBot.hideToken' : 'settings.telegramBot.showToken') }}
          </BaseButton>
        </div>

        <fieldset class="space-y-1 text-sm text-autobot-text-primary">
          <legend class="font-semibold">{{ $t('settings.telegramBot.modeLabel') }}</legend>
          <label class="flex items-center gap-2">
            <input v-model="ingestMode" type="radio" value="webhook" />
            {{ $t('settings.telegramBot.modeWebhook') }}
          </label>
          <label class="flex items-center gap-2">
            <input v-model="ingestMode" type="radio" value="polling" />
            {{ $t('settings.telegramBot.modePolling') }}
          </label>
          <p v-if="ingestMode === 'polling'" class="text-autobot-text-tertiary">
            {{ $t('settings.telegramBot.modePollingHint') }}
          </p>
        </fieldset>

        <BaseInput
          v-if="ingestMode === 'webhook'"
          v-model="webhookUrl"
          name="webhookUrl"
          type="url"
          :label="$t('settings.telegramBot.webhookLabel')"
          :placeholder="$t('settings.telegramBot.webhookPlaceholder')"
          :helper-text="$t('settings.telegramBot.webhookHint')"
        />

        <BaseAlert v-if="configured && activeMode === 'polling'" variant="info" :message="$t('settings.telegramBot.activePolling')" />
        <BaseAlert
          v-else-if="currentWebhookUrl"
          variant="info"
          :message="$t('settings.telegramBot.activeWebhook', { url: currentWebhookUrl })"
        />
        <BaseAlert v-if="saveError" variant="error" :message="saveError" data-testid="telegram-save-failed" />

        <div class="flex justify-end">
          <BaseButton type="submit" :disabled="!botToken || saving">
            {{ $t(saving ? 'settings.telegramBot.saving' : 'settings.telegramBot.save') }}
          </BaseButton>
        </div>
      </form>
    </BaseCard>
  </div>
</template>
