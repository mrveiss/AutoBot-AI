<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  McpServersSettings: the external MCP servers AutoBot connects to, and the tokens with which outside clients reach
  AutoBot's own tools (#16825, #22217). Moved from the main app (#17814). The built-in bridges and their tools are
  another screen: Tools > MCP Registry.
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseModal, BaseTable, BaseTabs, createLogger } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import type { MCPServer } from '@/composables/autobotAdminModels'
import { useMcpExternalServersApi, type McpTransport } from '@/composables/useMcpExternalServersApi'
import McpClientTokensPanel from './McpClientTokensPanel.vue'
import McpServerFormModal from './McpServerFormModal.vue'

const NS = 'settings.mcpServers'
const logger = createLogger('McpServersSettings')
const { t } = useI18n()
const { list, remove } = useMcpExternalServersApi()

const activeTab = ref('servers')
const tabs = computed(() => [
  { value: 'servers', label: t(`${NS}.tabServers`) },
  { value: 'tokens', label: t(`${NS}.tabTokens`) },
])

const servers = ref<MCPServer[]>([])
const loading = ref(false)
const error = ref('')
const formOpen = ref(false)
const editTarget = ref<MCPServer | null>(null)
const deleteTarget = ref<MCPServer | null>(null)
const deleting = ref(false)
const deleteError = ref('')

const TRANSPORT_LABELS: Record<McpTransport, string> = {
  stdio: 'transportStdio',
  sse: 'transportSse',
  streamable_http: 'transportStreamableHttp',
}
const transportLabel = (transport: string): string => t(`${NS}.${TRANSPORT_LABELS[transport as McpTransport]}`)

const columns = computed(() => [
  { key: 'name', label: t(`${NS}.colName`) },
  { key: 'transport', label: t(`${NS}.colTransport`) },
  { key: 'target', label: t(`${NS}.colTarget`), wrap: true },
  { key: 'credential', label: t(`${NS}.colCredential`) },
  { key: 'roles', label: t(`${NS}.colRoles`), wrap: true },
  { key: 'status', label: t(`${NS}.colStatus`) },
])
// BaseTable rows are plain records; the response interface carries no index signature.
const rows = computed(() => servers.value.map((server) => ({ ...server })))
const asServer = (row: unknown): MCPServer => row as MCPServer

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    servers.value = await list()
  } catch (err) {
    error.value = autobotApiErrorMessage(err, t(`${NS}.loadFailed`))
    logger.error('Failed to list external MCP servers', err)
  } finally {
    loading.value = false
  }
}

function openForm(server: MCPServer | null): void {
  editTarget.value = server
  formOpen.value = true
}

async function onSaved(): Promise<void> {
  formOpen.value = false
  await load()
}

function confirmDelete(server: MCPServer): void {
  deleteError.value = ''
  deleteTarget.value = server
}

async function doDelete(): Promise<void> {
  if (!deleteTarget.value) return
  deleting.value = true
  deleteError.value = ''
  try {
    await remove(deleteTarget.value.server_id)
    deleteTarget.value = null
    await load()
  } catch (err) {
    deleteError.value = autobotApiErrorMessage(err, t(`${NS}.deleteFailed`))
    logger.error('Failed to delete the external MCP server', err)
  } finally {
    deleting.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-4">
    <div class="flex items-center justify-between gap-4">
      <div>
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.mcpServers.title') }}</h2>
        <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.mcpServers.subtitle') }}</p>
      </div>
      <router-link to="/tools/mcp" class="text-sm text-autobot-text-link" data-testid="mcp-registry-link">
        {{ $t('settings.mcpServers.registryLink') }}
      </router-link>
    </div>

    <BaseTabs v-model="activeTab" :items="tabs" :label="$t('settings.mcpServers.tabsLabel')">
      <template #panel-servers>
        <div class="flex justify-end gap-2 mb-3">
          <BaseButton size="sm" data-testid="mcp-server-new" @click="openForm(null)">{{ $t('settings.mcpServers.newServer') }}</BaseButton>
          <BaseButton size="sm" variant="secondary" :disabled="loading" @click="load">{{ $t('common.refresh') }}</BaseButton>
        </div>
        <BaseAlert v-if="error" variant="error" class="mb-3" :message="error" data-testid="mcp-servers-failed" />
        <BaseTable
          v-if="!error || servers.length"
          row-key="server_id"
          :columns="columns"
          :rows="rows"
          :loading="loading && !servers.length"
          :loading-label="$t('settings.mcpServers.loading')"
          :empty-title="$t('settings.mcpServers.empty')"
          :aria-label="$t('settings.mcpServers.title')"
          :actions-label="$t('settings.mcpServers.colActions')"
        >
          <template #cell-transport="{ row }">
            <BaseBadge size="sm">{{ transportLabel(asServer(row).transport) }}</BaseBadge>
          </template>
          <template #cell-target="{ row }">
            <span class="font-mono">{{ asServer(row).command || asServer(row).url || '—' }}</span>
          </template>
          <template #cell-credential="{ row }">
            <BaseBadge :variant="asServer(row).has_credential ? 'success' : 'neutral'" size="sm">
              {{ asServer(row).has_credential ? $t('settings.mcpServers.credentialSet') : $t('settings.mcpServers.credentialNone') }}
            </BaseBadge>
          </template>
          <template #cell-roles="{ row }">{{ asServer(row).allowed_roles.join(', ') }}</template>
          <template #cell-status="{ row }">
            <BaseBadge :variant="asServer(row).enabled ? 'success' : 'neutral'" size="sm">
              {{ asServer(row).enabled ? $t('settings.mcpServers.statusEnabled') : $t('settings.mcpServers.statusDisabled') }}
            </BaseBadge>
          </template>
          <template #actions="{ row }">
            <span class="flex gap-2">
              <BaseButton size="sm" variant="secondary" data-testid="mcp-server-edit" @click="openForm(asServer(row))">{{ $t('common.edit') }}</BaseButton>
              <BaseButton size="sm" variant="error" data-testid="mcp-server-delete" @click="confirmDelete(asServer(row))">{{ $t('common.delete') }}</BaseButton>
            </span>
          </template>
        </BaseTable>
      </template>
      <template #panel-tokens>
        <McpClientTokensPanel />
      </template>
    </BaseTabs>

    <McpServerFormModal :open="formOpen" :server="editTarget" @close="formOpen = false" @saved="onSaved" />

    <BaseModal
      :model-value="!!deleteTarget"
      :title="$t('settings.mcpServers.deleteTitle')"
      :close-label="$t('ui.modal.closeDialog')"
      :width="420"
      :locked="deleting"
      @close="deleteTarget = null"
    >
      <BaseAlert v-if="deleteError" variant="error" class="mb-3" :message="deleteError" data-testid="mcp-server-delete-failed" />
      <p v-if="deleteTarget" class="text-sm text-autobot-text-secondary">
        {{ $t('settings.mcpServers.deleteConfirm') }} <strong>{{ deleteTarget.name }}</strong>?
        {{ $t('settings.mcpServers.deleteUndone') }}
      </p>
      <template #actions>
        <BaseButton variant="secondary" :disabled="deleting" data-testid="mcp-server-delete-cancel" @click="deleteTarget = null">{{ $t('common.cancel') }}</BaseButton>
        <BaseButton variant="error" :disabled="deleting" data-testid="mcp-server-delete-confirm" @click="doDelete">{{ $t('common.delete') }}</BaseButton>
      </template>
    </BaseModal>
  </div>
</template>
