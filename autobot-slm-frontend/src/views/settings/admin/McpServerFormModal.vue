<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  McpServerFormModal: register or edit one external MCP server (#16825, moved with its screen in #17814).
  A stored credential is never sent back by the server, so the fields start empty; leaving the authentication at
  "None" on an edit keeps the stored one. What was typed is dropped when the dialog closes.
-->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCheckbox, BaseFormField, BaseInput, BaseModal, createLogger } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import type { MCPServer } from '@/composables/autobotAdminModels'
import { useMcpExternalServersApi, type McpAuthType, type McpTransport } from '@/composables/useMcpExternalServersApi'

const props = defineProps<{ open: boolean; server: MCPServer | null }>()
const emit = defineEmits<{ close: []; saved: [] }>()

const NS = 'settings.mcpServers'
const PLATFORM_ROLES = ['admin', 'superadmin', 'operator', 'analyst', 'editor', 'user', 'readonly'] as const
/** Examples shown in the empty fields: a command line and an address, not prose. */
const COMMAND_EXAMPLE = 'npx -y @modelcontextprotocol/server-example'
const URL_EXAMPLE = 'https://example.com/mcp'
const SELECT_CLASS = 'w-full px-3 py-2 border border-autobot-border-strong rounded-md text-sm bg-autobot-bg-secondary text-autobot-text-primary'
const logger = createLogger('McpServerFormModal')
const { t } = useI18n()
const { create, update } = useMcpExternalServersApi()

function defaultForm() {
  return {
    name: '',
    transport: 'stdio' as McpTransport,
    command: '',
    url: '',
    enabled: true,
    auth_type: '' as McpAuthType,
    allowed_roles: ['admin'] as string[],
    token: '',
    key: '',
    header: 'X-Api-Key',
    username: '',
    password: '',
  }
}

const form = ref(defaultForm())
const saving = ref(false)
const error = ref('')

function formFor(server: MCPServer | null) {
  if (!server) return defaultForm()
  return {
    ...defaultForm(),
    name: server.name,
    transport: server.transport as McpTransport,
    command: server.command ?? '',
    url: server.url ?? '',
    enabled: server.enabled,
    allowed_roles: [...server.allowed_roles],
  }
}

watch(
  () => props.open,
  (open) => {
    error.value = ''
    form.value = open ? formFor(props.server) : defaultForm()
  },
  { immediate: true },
)

function credentials(): Record<string, string> | undefined {
  const { auth_type, token, key, header, username, password } = form.value
  if (auth_type === 'BearerAuth') return { token }
  if (auth_type === 'ApiKeyAuth') return { key, header }
  if (auth_type === 'BasicAuth') return { username, password }
  return undefined
}

function payload() {
  const { name, transport, command, url, enabled, auth_type, allowed_roles } = form.value
  return {
    name,
    enabled,
    command: transport === 'stdio' ? command : undefined,
    url: transport !== 'stdio' ? url : undefined,
    auth_type: auth_type || undefined,
    credentials: credentials(),
    allowed_roles,
  }
}

function toggleRole(role: string, on: boolean): void {
  const roles = form.value.allowed_roles.filter((known) => known !== role)
  form.value.allowed_roles = on ? [...roles, role] : roles
}

async function submit(): Promise<void> {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    if (props.server) await update(props.server.server_id, payload())
    else await create({ ...payload(), transport: form.value.transport })
    emit('saved')
  } catch (err) {
    error.value = autobotApiErrorMessage(err, t(`${NS}.saveFailed`))
    logger.error('Failed to save the external MCP server', err instanceof Error ? err.message : err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <BaseModal
    :model-value="open"
    :title="server ? $t('settings.mcpServers.modalEditTitle') : $t('settings.mcpServers.modalNewTitle')"
    :close-label="$t('ui.modal.closeDialog')"
    :width="560"
    :locked="saving"
    @close="emit('close')"
  >
    <BaseAlert v-if="error" variant="error" class="mb-3" :message="error" data-testid="mcp-server-save-failed" />
    <form id="mcp-server-form" class="flex flex-col gap-4" @submit.prevent="submit">
      <BaseInput v-model="form.name" name="name" required :label="$t('settings.mcpServers.fieldName')" />
      <BaseFormField :label="$t('settings.mcpServers.fieldTransport')" required>
        <template #default="{ id }">
          <select :id="id" v-model="form.transport" name="transport" :class="SELECT_CLASS" :disabled="!!server">
            <option value="stdio">{{ $t('settings.mcpServers.transportStdio') }}</option>
            <option value="sse">{{ $t('settings.mcpServers.transportSse') }}</option>
            <option value="streamable_http">{{ $t('settings.mcpServers.transportStreamableHttp') }}</option>
          </select>
        </template>
      </BaseFormField>
      <BaseInput
        v-if="form.transport === 'stdio'"
        v-model="form.command"
        name="command"
        required
        :placeholder="COMMAND_EXAMPLE"
        :label="$t('settings.mcpServers.fieldCommand')"
      />
      <BaseInput v-else v-model="form.url" name="url" type="url" required :placeholder="URL_EXAMPLE" :label="$t('settings.mcpServers.fieldUrl')" />
      <BaseFormField :label="$t('settings.mcpServers.fieldAuthType')" :hint="server ? $t('settings.mcpServers.authEditHint') : undefined">
        <template #default="{ id }">
          <select :id="id" v-model="form.auth_type" name="auth_type" :class="SELECT_CLASS">
            <option value="">{{ $t('settings.mcpServers.authNone') }}</option>
            <option value="BearerAuth">{{ $t('settings.mcpServers.authBearer') }}</option>
            <option value="ApiKeyAuth">{{ $t('settings.mcpServers.authApiKey') }}</option>
            <option value="BasicAuth">{{ $t('settings.mcpServers.authBasic') }}</option>
          </select>
        </template>
      </BaseFormField>

      <BaseInput v-if="form.auth_type === 'BearerAuth'" v-model="form.token" name="token" type="password" autocomplete="new-password" required :label="$t('settings.mcpServers.fieldToken')" />
      <div v-else-if="form.auth_type === 'ApiKeyAuth'" class="grid grid-cols-2 gap-3">
        <BaseInput v-model="form.key" name="key" type="password" autocomplete="new-password" required :label="$t('settings.mcpServers.fieldApiKey')" />
        <BaseInput v-model="form.header" name="header" :label="$t('settings.mcpServers.fieldHeader')" />
      </div>
      <div v-else-if="form.auth_type === 'BasicAuth'" class="grid grid-cols-2 gap-3">
        <BaseInput v-model="form.username" name="username" required :label="$t('settings.mcpServers.fieldUsername')" />
        <BaseInput v-model="form.password" name="password" type="password" autocomplete="new-password" required :label="$t('settings.mcpServers.fieldPassword')" />
      </div>

      <fieldset class="m-0 border-0 p-0">
        <legend class="mb-1 text-sm font-medium text-autobot-text-secondary">{{ $t('settings.mcpServers.fieldAllowedRoles') }}</legend>
        <div class="flex flex-wrap gap-3">
          <BaseCheckbox
            v-for="role in PLATFORM_ROLES"
            :key="role"
            :name="`role-${role}`"
            :model-value="form.allowed_roles.includes(role)"
            @update:model-value="toggleRole(role, $event)"
          >
            {{ role }}
          </BaseCheckbox>
        </div>
      </fieldset>
      <BaseCheckbox v-model="form.enabled" name="enabled">{{ $t('settings.mcpServers.fieldEnabled') }}</BaseCheckbox>
    </form>
    <template #actions>
      <BaseButton variant="secondary" :disabled="saving" @click="emit('close')">{{ $t('common.cancel') }}</BaseButton>
      <BaseButton type="submit" form="mcp-server-form" :disabled="saving">
        {{ server ? $t('settings.mcpServers.saveChanges') : $t('settings.mcpServers.createServer') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>
