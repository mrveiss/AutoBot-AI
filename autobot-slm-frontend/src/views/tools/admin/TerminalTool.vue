// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss

<script setup lang="ts">
/**
 * TerminalTool - SSH Terminal Interface
 *
 * Uses @autobot/terminal SshTerminal for real xterm.js + WebSocket SSH.
 * GH#4983: Replaced fake text-input with real SSH terminal plugin.
 */

import { ref, computed, onMounted, watch } from 'vue'
import { SshTerminal } from '@autobot/terminal'
import { BaseAlert, createLogger } from '@autobot/ui'
import { getSlmApiBase } from '@/config/ssot-config'
import { useAuthStore } from '@/stores/auth'
import { useFleetStore } from '@/stores/fleet'

const logger = createLogger('TerminalTool')

interface Host {
  id: string
  name: string
  ip: string
  description: string
}

// #15227: the selector used to be `getHosts()` — a literal array of the seven
// VMs the fleet had when it was written, so a node enrolled since was
// unreachable from this page and a node retired still appeared on it. The SLM
// node registry defines the fleet; this reads it, and says so when it cannot.
const fleet = useFleetStore()

const hosts = computed<Host[]>(() =>
  fleet.nodeList.map(node => ({
    id: node.node_id,
    name: node.hostname,
    ip: node.ip_address,
    description: (node.roles ?? []).join(', '),
  })),
)

const selectedHostId = ref('')
const isConnected = ref(false)
const connectionError = ref<string | null>(null)

const currentHost = computed(() => hosts.value.find(h => h.id === selectedHostId.value))

/**
 * What the page is showing, so an empty selector and an unreadable registry
 * never look alike (#15227). `hasNodes` is checked before `failed` on purpose:
 * a refresh that fails after a good read leaves the previous list on screen,
 * and that list is stale, not absent — the banner says which.
 */
const nodeListState = computed<'loading' | 'failed' | 'empty' | 'ready'>(() => {
  if (fleet.isLoading && hosts.value.length === 0) return 'loading'
  if (fleet.error) return 'failed'
  if (hosts.value.length === 0) return 'empty'
  return 'ready'
})

const isShowingStaleList = computed(() => Boolean(fleet.error) && hosts.value.length > 0)

async function loadNodes(): Promise<void> {
  try {
    await fleet.fetchNodes()
  } catch (e) {
    logger.error('Failed to load the fleet node list:', e)
  }
}

// Keep a valid selection without ever inventing one: the first node when
// nothing is selected, and nothing at all when the fleet is empty.
watch(
  hosts,
  list => {
    if (!list.some(h => h.id === selectedHostId.value)) {
      selectedHostId.value = list[0]?.id ?? ''
    }
  },
  { immediate: true },
)

onMounted(loadNodes)

// #14991: the backend now authenticates this handshake. SshTerminal has no
// store of its own, so this app supplies the token it already holds for
// every other SLM API call (stores/auth.ts).
const authToken = computed(() => useAuthStore().token)

// #15230: the SLM backend serves no `/terminal/ws/ssh/` WebSocket yet, so no session can open from
// this page: the handshake is refused and `onError` shows the component's error in the alert below.
// The path stays as the recorded gap (`_KNOWN_UNSERVED` in
// repo_tests/slm_frontend_calls_reach_served_routes_test.py) until #15230 decides what serves it.
const sshSocketBasePath = `${getSlmApiBase()}/terminal/ws/ssh/`

function onConnected() {
  isConnected.value = true
  connectionError.value = null
  logger.info('SSH session connected to', selectedHostId.value)
}

function onDisconnected() {
  isConnected.value = false
  logger.info('SSH session disconnected from', selectedHostId.value)
}

function onError(message: string) {
  connectionError.value = message
  isConnected.value = false
  logger.error('SSH session error:', message)
}
</script>

<template>
  <div class="p-6 h-full flex flex-col">
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border flex-1 flex flex-col overflow-hidden">
      <!-- Header -->
      <div class="bg-autobot-bg-tertiary border-b border-autobot-border px-4 py-2 flex items-center justify-between">
        <div class="flex items-center gap-4">
          <div class="flex gap-1.5">
            <div class="w-3 h-3 bg-autobot-dot-bad rounded-full"></div>
            <div class="w-3 h-3 bg-autobot-dot-warn rounded-full"></div>
            <div class="w-3 h-3 bg-autobot-dot-ok rounded-full"></div>
          </div>

          <div class="flex items-center gap-2 text-sm">
            <svg class="w-4 h-4 text-autobot-text-link" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 9l3 3-3 3m5 0h3M5 20h14a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
            </svg>
            <span class="font-medium">{{ $t('tools.admin.terminalTool.systemTerminal') }}</span>
          </div>

          <select
            v-model="selectedHostId"
            :disabled="isConnected || nodeListState !== 'ready'"
            class="text-sm px-3 py-1 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary disabled:opacity-50"
          >
            <option v-for="host in hosts" :key="host.id" :value="host.id">
              {{ host.name }} ({{ host.ip }})
            </option>
          </select>

          <span v-if="nodeListState === 'loading'" class="text-xs text-autobot-text-tertiary">
            {{ $t('tools.admin.terminalTool.loadingNodes') }}
          </span>
          <span v-else-if="nodeListState === 'empty'" class="text-xs text-autobot-text-tertiary">
            {{ $t('tools.admin.terminalTool.noNodesEnrolled') }}
          </span>
        </div>

        <div class="flex items-center gap-1.5 text-xs">
          <div class="w-2 h-2 rounded-full" :class="isConnected ? 'bg-autobot-dot-ok' : 'bg-autobot-dot-bad'"></div>
          <span class="text-autobot-text-secondary">{{ isConnected ? $t('tools.admin.terminalTool.connected') : $t('tools.admin.terminalTool.disconnected') }}</span>
        </div>
      </div>

      <!-- #15227: an unreadable node list is never shown as an empty or a
           current fleet. It says which it is, and offers the retry. -->
      <BaseAlert
        v-if="fleet.error"
        variant="warning"
        size="compact"
        class="m-3"
        :message="isShowingStaleList
          ? $t('tools.admin.terminalTool.nodeListStale')
          : $t('tools.admin.terminalTool.nodeListUnavailable')"
      >
        <template #actions>
          <button
            class="px-2 py-1 text-xs border border-autobot-warning-light rounded-sm hover:bg-autobot-pill-warn-bg transition-colors"
            :disabled="fleet.isLoading"
            @click="loadNodes"
          >
            {{ $t('tools.admin.terminalTool.retryNodeList') }}
          </button>
        </template>
      </BaseAlert>

      <BaseAlert v-if="connectionError" variant="error" class="m-3" :message="connectionError" />

      <div class="flex-1 overflow-hidden">
        <SshTerminal
          v-if="selectedHostId"
          :host-id="selectedHostId"
          :ws-base-path="sshSocketBasePath"
          :auth-token="authToken"
          class="h-full"
          @connected="onConnected"
          @disconnected="onDisconnected"
          @error="onError"
        />
        <div v-else class="h-full flex items-center justify-center text-autobot-text-tertiary text-sm">
          <span v-if="nodeListState === 'loading'">{{ $t('tools.admin.terminalTool.loadingNodes') }}</span>
          <span v-else-if="nodeListState === 'failed'">{{ $t('tools.admin.terminalTool.nodeListUnavailable') }}</span>
          <span v-else-if="nodeListState === 'empty'">{{ $t('tools.admin.terminalTool.noNodesEnrolled') }}</span>
          <span v-else>{{ $t('tools.admin.terminalTool.selectAHostAboveToStart') }}</span>
        </div>
      </div>
    </div>

    <div v-if="currentHost" class="mt-4 p-4 bg-autobot-bg-tertiary rounded-lg">
      <div class="flex items-center justify-between">
        <div>
          <h3 class="font-medium text-autobot-text-primary">{{ currentHost.name }}</h3>
          <p class="text-sm text-autobot-text-secondary">{{ currentHost.description }}</p>
        </div>
        <code class="text-sm bg-autobot-bg-active px-2 py-1 rounded-sm">{{ currentHost.ip }}</code>
      </div>
    </div>
  </div>
</template>
