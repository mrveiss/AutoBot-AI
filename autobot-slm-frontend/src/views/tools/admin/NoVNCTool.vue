// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss

<script setup lang="ts">
import { BaseAlert, createLogger } from '@autobot/ui'
/**
 * NoVNCTool - noVNC Remote Desktop Viewer
 *
 * Uses @autobot/vnc plugin (VncViewer + VncScreen + VncToolbar). The desktop comes over the SLM's own
 * signed-in relay and is drawn in this page: no node address is opened by the browser (#22144).
 * GH#4985: Migrated to shared plugin components.
 */

import { ref, shallowRef, computed, onBeforeUnmount, onMounted } from 'vue'
import { VncScreen, VncViewer, VncToolbar } from '@autobot/vnc'
import type { VncHost, VncScreenClosed, VncToolbarControls } from '@autobot/vnc'
import { useI18n } from 'vue-i18n'
import { VNC_CONNECT_TIMEOUT_MS, closedTextKey, loadVncClient, openVncSocket } from '@/config/vnc-client'
import { useSlmApi } from '@/composables/useSlmApi'

const logger = createLogger('NoVNCTool')
/** The drawn desktop's element, which the toolbar makes full screen. */
const SCREEN_ID = 'slm-vnc-screen'
const api = useSlmApi()
const { t } = useI18n()

const session = ref<'closed' | 'connecting' | 'connected'>('closed')
const loading = computed(() => session.value === 'connecting')
const isConnected = computed(() => session.value === 'connected')
const loadingEndpoints = ref(false)
const error = ref<string | null>(null)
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
      websocketUrl: ep.websocket_url,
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

let giveUp: ReturnType<typeof setTimeout> | undefined
/** The toolbar's controls, given by the desktop when it answers. */
const desktop = shallowRef<VncToolbarControls | null>(null)

/** Ends the session; VncScreen leaves the page and closes its socket. */
function end(message: string | null): void {
  clearTimeout(giveUp)
  desktop.value = null
  session.value = 'closed'
  error.value = message
}

/** Shows VncScreen, which connects. "Connected" is what the desktop says, not that a socket opened. */
function connect(): void {
  const host = currentHost.value
  if (!host?.websocketUrl) { error.value = t('tools.admin.noVNCTool.selectHostError'); return }
  error.value = null
  session.value = 'connecting'
  giveUp = setTimeout(() => end(t('tools.admin.noVNCTool.connectFailed', { name: host.name })), VNC_CONNECT_TIMEOUT_MS)
}

function onConnected(controls: VncToolbarControls): void {
  clearTimeout(giveUp)
  desktop.value = controls
  session.value = 'connected'
}

function onClosed(why: VncScreenClosed): void {
  logger.warn('VNC connection closed:', why.code, why.reason, why.error)
  end(t(closedTextKey(why.code, isConnected.value), { name: currentHost.value?.name ?? '' }))
}

function disconnect(): void { end(null) }

function onToolbarError(message: string) { error.value = message }

onMounted(() => fetchDynamicEndpoints())
onBeforeUnmount(() => clearTimeout(giveUp))
</script>

<template>
  <div class="p-6 h-full flex flex-col">
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border flex-1 flex flex-col overflow-hidden">
      <!-- Header -->
      <div class="bg-autobot-bg-tertiary border-b border-autobot-border px-4 py-3 flex items-center justify-between">
        <div class="flex items-center gap-4">
          <div class="flex items-center gap-2">
            <svg class="w-5 h-5 text-autobot-text-link" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
            </svg>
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
            class="p-1.5 text-autobot-text-tertiary hover:bg-autobot-bg-active rounded-sm transition-colors disabled:opacity-50"
            :title="$t('tools.admin.noVNCTool.refreshVNCEndpoints')"
          >
            <svg class="w-4 h-4" :class="{ 'animate-spin': loadingEndpoints }" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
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
        <VncViewer :model-value="session !== 'closed'" :host="currentHost" class="h-full">
          <template #screen>
            <VncScreen
              :id="SCREEN_ID"
              :open-socket="() => openVncSocket(currentHost?.websocketUrl ?? '')" :load-client="loadVncClient"
              :no-picture-text="t('tools.admin.noVNCTool.noPictureYet')"
              @connected="onConnected" @closed="onClosed"
            />
          </template>
        </VncViewer>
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

    <div v-if="desktop" class="mt-4">
      <VncToolbar :connected="isConnected" :controls="desktop" :frame-id="SCREEN_ID" @error="onToolbarError" />
    </div>
  </div>
</template>
