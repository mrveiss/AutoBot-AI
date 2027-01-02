<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  McpClientTokensPanel (#22217): the tokens with which outside MCP clients reach AutoBot's own tools. The full
  token is shown once, in the dialog that made it, and is gone when that dialog closes.
-->
<template>
  <BaseCard flush :title="t(`${NS}.title`)" :subtitle="t(`${NS}.subtitle`)" data-testid="mcp-client-tokens">
    <template #actions>
      <BaseButton size="sm" data-testid="mcp-token-new" @click="open">{{ t(`${NS}.new`) }}</BaseButton>
      <BaseButton size="sm" variant="secondary" :disabled="loading" @click="load">{{ t('common.refresh') }}</BaseButton>
    </template>

    <BaseAlert v-if="loadFailed" class="m-4" variant="error" :message="t(`${NS}.loadFailed`)" data-testid="mcp-tokens-failed" />
    <BaseTable
      v-if="!loadFailed || tokens?.length"
      row-key="token_id"
      :columns="columns"
      :rows="tokens ?? []"
      :loading="loading && !tokens"
      :loading-label="t('common.loading')"
      :aria-label="t(`${NS}.title`)"
      :empty-title="t(`${NS}.empty`)"
    >
      <template #cell-label="{ row }">
        {{ row.label || t(`${NS}.noLabel`) }}
        <span class="block text-xs text-autobot-text-tertiary font-mono">{{ row.token_id }}</span>
        <BaseBadge v-if="row.mint_again" size="sm" variant="warning" data-testid="mcp-token-mint-again">{{ t(`${NS}.mintAgain`) }}</BaseBadge>
      </template>
      <template #cell-scopes="{ row }">
        <span class="flex flex-wrap gap-1">
          <BaseBadge v-for="scope in (row.scopes as string[])" :key="scope" size="sm">{{ scopeName(scope) }}</BaseBadge>
        </span>
      </template>
    </BaseTable>

    <BaseModal
      :model-value="isOpen"
      :title="created ? t(`${NS}.createdTitle`) : t(`${NS}.new`)"
      :close-label="t('ui.modal.closeDialog')"
      :width="520"
      :locked="!!created || saving"
      @close="close"
    >
      <div v-if="created" class="flex flex-col gap-4" data-testid="mcp-token-created">
        <BaseAlert variant="warning" :message="t(`${NS}.shownOnce`)" />
        <BaseInput ref="tokenField" :model-value="created.token" readonly autocomplete="off" :label="t(`${NS}.token`)" />
        <BaseButton variant="secondary" data-testid="mcp-token-copy" @click="copyToken(created.token)">
          {{ copied ? t('common.copied') : t('common.copy') }}
        </BaseButton>
        <BaseAlert v-if="copyFailed" variant="error" :message="t(`${NS}.copyFailed`)" data-testid="mcp-token-copy-failed" />
      </div>
      <form v-else id="mcp-token-form" class="flex flex-col gap-4" @submit.prevent="submit">
        <BaseInput ref="nameField" v-model="label" required :disabled="saving" :label="t(`${NS}.label`)" :helper-text="t(`${NS}.labelHint`)" />
        <fieldset class="m-0 border-0 p-0">
          <legend class="mb-1 text-sm font-medium text-autobot-text-secondary">{{ t(`${NS}.scopes`) }}</legend>
          <BaseCheckbox
            v-for="scope in MCP_TOKEN_SCOPES"
            :key="scope"
            class="w-full"
            :name="scope"
            :disabled="saving"
            :model-value="scopes.includes(scope)"
            @update:model-value="toggle(scope, $event)"
          >
            {{ scopeName(scope) }}
            <span class="block text-xs text-autobot-text-tertiary">{{ t(`${NS}.scopeHint.${scope}`) }}</span>
          </BaseCheckbox>
        </fieldset>
        <p class="m-0 text-sm text-autobot-text-tertiary">{{ t(`${NS}.noExpiry`) }}</p>
        <BaseAlert v-if="createFailed" variant="error" :message="t(`${NS}.createFailed`)" data-testid="mcp-token-create-failed" />
      </form>
      <template #actions>
        <BaseButton v-if="created" data-testid="mcp-token-done" @click="close">{{ t(`${NS}.done`) }}</BaseButton>
        <template v-else>
          <BaseButton variant="secondary" :disabled="saving" @click="close">{{ t('common.cancel') }}</BaseButton>
          <BaseButton type="submit" form="mcp-token-form" :disabled="saving || !label.trim() || !scopes.length">
            {{ t(`${NS}.create`) }}
          </BaseButton>
        </template>
      </template>
    </BaseModal>
  </BaseCard>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, BaseCheckbox, BaseInput, BaseModal, BaseTable, createDateFormatter } from '@autobot/ui'
import { useClipboard } from '@/composables/useClipboard'
import {
  MCP_TOKEN_SCOPES,
  useMcpClientTokens,
  type CreatedMcpClientToken,
  type McpTokenScope,
} from '@/composables/useMcpClientTokens'
import { createLogger } from '@/utils/debugUtils'

const NS = 'admin.mcpServers.tokens'
const { t } = useI18n()
const logger = createLogger('McpClientTokensPanel')
const { tokens, loading, loadFailed, load, create } = useMcpClientTokens()
const { copy, copied, resetCopied } = useClipboard()

const formatTime = createDateFormatter({ unit: 'seconds', emptyText: () => t(`${NS}.never`) })
const asTime = (value: unknown): string => formatTime(value as number | null)
const columns = computed(() => [
  { key: 'label', label: t(`${NS}.label`) },
  { key: 'scopes', label: t(`${NS}.scopes`) },
  { key: 'created_at', label: t(`${NS}.createdAt`), formatter: asTime },
  { key: 'last_used', label: t(`${NS}.lastUsed`), formatter: asTime },
])

const isOpen = ref(false)
const saving = ref(false)
const createFailed = ref(false)
const copyFailed = ref(false)
const nameField = ref<InstanceType<typeof BaseInput> | null>(null)
const tokenField = ref<InstanceType<typeof BaseInput> | null>(null)
const label = ref('')
const scopes = ref<McpTokenScope[]>([])
/** Holds the full token only while its dialog is open. */
const created = ref<CreatedMcpClientToken | null>(null)

/** A scope this page doesn't know is shown as the server names it. */
function scopeName(scope: string): string {
  return MCP_TOKEN_SCOPES.some((known) => known === scope) ? t(`${NS}.scope.${scope}`) : scope
}

function toggle(scope: McpTokenScope, on: boolean): void {
  scopes.value = MCP_TOKEN_SCOPES.filter((known) => (known === scope ? on : scopes.value.includes(known)))
}

function open(): void {
  label.value = ''
  scopes.value = []
  createFailed.value = false
  copyFailed.value = false
  isOpen.value = true
}

function close(): void {
  isOpen.value = false
  created.value = null
  resetCopied()
}

async function copyToken(token: string): Promise<void> {
  const done = await copy(token)
  if (created.value?.token === token) copyFailed.value = !done
  else resetCopied() // its dialog was closed meanwhile: neither the result nor the text stays for the next one
}

async function submit(): Promise<void> {
  if (saving.value) return
  saving.value = true
  createFailed.value = false
  try {
    created.value = await create(label.value.trim(), scopes.value)
  } catch (err) {
    createFailed.value = true
    logger.error('Could not create the MCP client token', err)
  } finally {
    saving.value = false
  }
  void load() // also after a failure: the token may exist although its answer was lost
  await nextTick()
  const field = created.value ? tokenField : nameField
  field.value?.focus() // the button that had the focus is gone, or lost it while it was disabled
}

onMounted(load)
</script>
