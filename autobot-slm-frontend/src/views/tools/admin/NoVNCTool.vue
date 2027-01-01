// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss

<script setup lang="ts">
import { BaseAlert, createLogger, Icon } from '@autobot/ui'
/**
 * NoVNCTool - noVNC Remote Desktop Viewer
 *
 * Uses @autobot/vnc plugin (VncViewer + VncToolbar).
 * GH#4985: Migrated to shared plugin components.
 */

import { ref, computed, onMounted } from 'vue'
import { VncViewer, VncToolbar } from '@autobot/vnc'
import type { VncHost } from '@autobot/vnc'
import { useI18n } from 'vue-i18n'
import { getSlmApiBase } from '@/config/ssot-config'
import { probeVncWebsocket, vncClientUrlFromWebsocket } from '@/config/vnc-client'
import { useSlmApi } from '@/composables/useSlmApi'

const logger = createLogger('NoVNCTool')
const api = useSlmApi()
const { t } = useI18n()

const loading = ref(false)
const loadingEndpoints = ref(false)
const error = ref<string | null>(null)
const isConnected = ref(false)
const discoveryFailed = ref(false)

// Fleet hosts only (owner ruling 2026-11-23): the SLM tool reaches AutoBot's own infrastructure.
const dynamicHosts = ref<VncHost[]>([])
const selectedHostId = ref('')
const currentHost = computed(() => dynamicHosts.value.find(h => h.id === selectedHostId.value))

async function fetchDynamicEndpoints(): Promise<void> {
  loadingEndpoints.value = true
  try {
    const response = await api.getVncEndpoints()
    dynamicHosts.value = response.endpoints.map(ep => ({
      id: `slm-${ep.credential_id}`,
      name: ep.name || `${ep.hostname} (${ep.vnc_type})`,
      host: ep.ip_address,
      port: ep.port,
      description: t('tools.admin.noVNCTool.fleetEndpointDescription', { hostname: ep.hostname }),
      url: vncClientUrlFromWebsocket(ep.websocket_url),
      websocketUrl: ep.websocket_url,
      embeddable: true,
    }))
    if (!currentHost.value) selectedHostId.value = dynamicHosts.value[0]?.id ?? ''
    if (discoveryFailed.value) error.value = null // recovery is visible: the discovery error clears on success
    discoveryFailed.value = false
  } catch (e) {
    logger.warn('VNC endpoints API not available:', e)
    discoveryFailed.value = true // a failed request must stay distinguishable from an empty fleet
    error.value = t('tools.admin.noVNCTool.endpointsFailed')
  } finally {
    loadingEndpoints.value = false
  }
}

async function connect(): Promise<void> {
  const host = currentHost.value
  if (!host?.websocketUrl) { error.value = t('tools.admin.noVNCTool.selectHostError'); return }
  loading.value = true
  error.value = null
  try {
    await probeVncWebsocket(host.websocketUrl)
    if (currentHost.value?.id !== host.id) return // the selection moved during the probe: this success is not for it
    isConnected.value = true
  } catch (e) {
    logger.warn('VNC endpoint connect failed:', e)
    error.value = t('tools.admin.noVNCTool.connectFailed', { name: host.name })
  } finally {
    loading.value = false
  }
}

function disconnect(): void { isConnected.value = false }

function onToolbarError(message: string) { error.value = message }

onMounted(() => fetchDynamicEndpoints())
</script>

<template>
  <div class="p-6 h-full flex flex-col">
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border flex-1 flex flex-col overflow-hidden">
      <!-- Header -->
      <div class="bg-autobot-bg-tertiary border-b border-autobot-border px-4 py-3 flex items-center justify-between">
        <div class="flex items-center gap-4">
          <div class="flex items-center gap-2">
            <Icon name="desktop" class="text-autobot-text-link" />
            <span class="font-medium text-autobot-text-primary">{{ $t('tools.admin.noVNCTool.noVNCRemoteDesktop') }}</span>
          </div>

          <select
            v-model="selectedHostId"
            :disabled="isConnected || loadingEndpoints || loading"
            class="text-sm px-3 py-1.5 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary disabled:opacity-50"
          >
            <optgroup v-if="dynamicHosts.length > 0" :label="$t('tools.admin.noVNCTool.sLMManaged')">
              <option v-for="host in dynamicHosts" :key="host.id" :value="host.id">
                {{ host.name }} ({{ host.host }}:{{ host.port }})
              </option>
            </optgroup>
          </select>

          <button
            @click="fetchDynamicEndpoints"
            :disabled="loadingEndpoints || isConnected || loading"
            class="p-1.5 text-autobot-text-tertiary hover:bg-autobot-bg-active rounded-sm transition-colors disabled:opacity-50 flex"
            :title="$t('tools.admin.noVNCTool.refreshVNCEndpoints')"
          >
            <Icon name="refresh" size="sm" :spin="loadingEndpoints" />
          </button>

          <div class="flex items-center gap-2">
            <div class="w-2 h-2 rounded-full" :class="isConnected ? 'bg-autobot-dot-ok' : 'bg-autobot-dot-bad'"></div>
            <span class="text-xs text-autobot-text-secondary">{{ isConnected ? $t('tools.admin.noVNCTool.connected') : $t('tools.admin.noVNCTool.disconnected') }}</span>
          </div>
        </div>

        <div class="flex items-center gap-2">
          <button
            @click="isConnected ? disconnect() : connect()"
            :disabled="loading || !selectedHostId"
            :class="[
              'px-4 py-1.5 text-sm font-medium rounded-lg transition-colors',
              isConnected ? 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg hover:bg-(--bad-bg-hover)' : 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg hover:bg-(--ok-bg-hover)'
            ]"
          >
            <span v-if="loading">{{ $t('tools.admin.noVNCTool.connecting') }}</span>
            <span v-else>{{ isConnected ? $t('tools.admin.noVNCTool.disconnect') : $t('tools.admin.noVNCTool.connect') }}</span>
          </button>
        </div>
      </div>

      <BaseAlert v-if="error" variant="error" class="m-4" :message="error" />

      <div class="flex-1 overflow-hidden">
        <VncViewer v-model="isConnected" :host="currentHost" :loading="loading" class="h-full" />
      </div>
    </div>

    <div class="mt-4 p-4 bg-autobot-bg-tertiary rounded-lg">
      <h3 class="text-sm font-medium text-autobot-text-primary mb-2">{{ $t('tools.admin.noVNCTool.connectionInfo') }}</h3>
      <div class="grid grid-cols-2 gap-4 text-sm">
        <div>
          <span class="text-autobot-text-tertiary">{{ $t('tools.admin.noVNCTool.host') }}</span>
          <span class="ml-2 text-autobot-text-primary font-mono">{{ currentHost?.host || $t('tools.admin.noVNCTool.notSelected') }}</span>
        </div>
        <div>
          <span class="text-autobot-text-tertiary">{{ $t('tools.admin.noVNCTool.port') }}</span>
          <span class="ml-2 text-autobot-text-primary font-mono">{{ currentHost?.port || '-' }}</span>
        </div>
        <div>
          <span class="text-autobot-text-tertiary">{{ $t('tools.admin.noVNCTool.status') }}</span>
          <span :class="isConnected ? 'text-autobot-success' : 'text-autobot-error'" class="ml-2">
            {{ isConnected ? $t('tools.admin.noVNCTool.connected') : $t('tools.admin.noVNCTool.disconnected') }}
          </span>
        </div>
      </div>
    </div>

    <div class="mt-4">
      <VncToolbar :connected="isConnected" :api-base-url="getSlmApiBase()" @error="onToolbarError" />
    </div>
  </div>
</template>
