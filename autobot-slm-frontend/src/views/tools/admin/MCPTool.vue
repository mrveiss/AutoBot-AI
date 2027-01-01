// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, BaseButton, PollingPausedAlert, createLogger, ownValue } from '@autobot/ui'

const logger = createLogger('MCPTool')
/**
 * MCPTool - MCP Registry Manager
 *
 * Manage and monitor AutoBot's Model Context Protocol (MCP) tools and bridges.
 * Migrated from main AutoBot frontend - Issue #729.
 */

import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useAutobotApi } from '@/composables/useAutobotApi'
import { formatCompactRelativeTime } from '@/utils/dateUtils'

const api = useAutobotApi()

// State
const activeTab = ref<'bridges' | 'tools' | 'health'>('bridges')
const loading = ref(false)
const isRefreshing = ref(false)

interface MCPBridge {
  name: string
  description: string
  status: 'healthy' | 'degraded' | 'unavailable' | 'unknown' | 'error'
  enabled: boolean
  tool_count: number
  features: string[]
  endpoint: string
  error?: string
}

interface MCPTool {
  name: string
  description: string
  bridge: string
  endpoint: string
  input_schema: Record<string, unknown>
}

interface HealthCheck {
  bridge: string
  status: 'healthy' | 'degraded' | 'error'
  response_time_ms: number
  tool_count?: number
  error?: string
}

interface HealthData {
  status: string
  checks: HealthCheck[]
  timestamp: string
}

interface MCPStats {
  total_tools: number
  total_bridges: number
  healthy_bridges: number
}

const bridges = ref<MCPBridge[]>([])
const tools = ref<MCPTool[]>([])
const healthData = ref<HealthData>({ status: 'unknown', checks: [], timestamp: '' })
const stats = ref<MCPStats>({ total_tools: 0, total_bridges: 0, healthy_bridges: 0 })
const toolFilter = ref('')
const expandedTools = ref<Set<string>>(new Set())
const lastUpdated = ref<Date | null>(null)
// Issue #986: track load errors so we can show them instead of empty state
const loadError = ref<string | null>(null)

type BridgeAction = 'enable' | 'disable' | 'reload'
const busyBridges = ref<Set<string>>(new Set())
const actionError = ref<string | null>(null)
const REFRESH_INTERVAL_MS = 30000
// Issue #986: Safety timeout — force-clear loading if Promise.all hangs (TCP half-open / nginx
// holds connection open longer than axios timeout). 20s covers any realistic API round-trip.
let loadingTimeoutId: ReturnType<typeof setTimeout> | null = null

// Computed
const lastUpdatedTime = computed(() => {
  if (!lastUpdated.value) return 'Never'
  return formatCompactRelativeTime(lastUpdated.value)
})

const bridgeHealthClass = computed(() => {
  if (!stats.value.total_bridges) return 'text-autobot-text-tertiary'
  const ratio = stats.value.healthy_bridges / stats.value.total_bridges
  if (ratio === 1) return 'text-autobot-success'
  if (ratio >= 0.5) return 'text-autobot-warning'
  return 'text-autobot-error'
})

const bridgeHealthText = computed(() => {
  if (!stats.value.total_bridges) return 'No bridges configured'
  const ratio = stats.value.healthy_bridges / stats.value.total_bridges
  if (ratio === 1) return 'All systems operational'
  if (ratio >= 0.5) return 'Some systems degraded'
  return 'Multiple systems down'
})

const filteredTools = computed(() => {
  if (!toolFilter.value) return tools.value
  const filter = toolFilter.value.toLowerCase()
  return tools.value.filter(
    tool =>
      tool.name.toLowerCase().includes(filter) ||
      tool.description.toLowerCase().includes(filter) ||
      tool.bridge.toLowerCase().includes(filter)
  )
})

function getStatusClass(status: string): string {
  if (status === 'healthy') return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
  if (status === 'degraded') return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
  if (status === 'unknown') return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
  return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
}

function getBorderClass(status: string): string {
  const known: Record<string, string> = { healthy: 'border-autobot-success', degraded: 'border-autobot-warning' }
  return ownValue(known, status, (status === 'unknown' ? 'border-autobot-border' : 'border-autobot-error'))
}

function toggleToolSchema(toolName: string): void {
  if (expandedTools.value.has(toolName)) {
    expandedTools.value.delete(toolName)
  } else {
    expandedTools.value.add(toolName)
  }
  expandedTools.value = new Set(expandedTools.value)
}

/** Resolves true when the read succeeded; the poller counts a false as a failed tick. */
let bridgesRequest = 0 // only the newest list read may write the list (#22659)
async function fetchBridges(): Promise<boolean> {
  const token = ++bridgesRequest
  try {
    const list = (await api.getMCPBridges()) as unknown as MCPBridge[]
    if (token === bridgesRequest) bridges.value = list
    return true
  } catch (e) {
    logger.error('Failed to fetch MCP bridges:', e)
    return false
  }
}

async function fetchTools(): Promise<boolean> {
  try {
    tools.value = (await api.getMCPTools()) as unknown as MCPTool[]
    return true
  } catch (e) {
    logger.error('Failed to fetch MCP tools:', e)
    return false
  }
}

async function fetchHealth(): Promise<void> {
  try {
    healthData.value = (await api.getMCPHealth()) as unknown as HealthData
  } catch (e) {
    logger.error('Failed to fetch MCP health:', e)
  }
}

async function fetchStats(): Promise<boolean> {
  try {
    const data = await api.getMCPStats()
    stats.value = ((data.overview || data) as unknown as MCPStats) || { total_tools: 0, total_bridges: 0, healthy_bridges: 0 }
    return true
  } catch (e) {
    logger.error('Failed to fetch MCP stats:', e)
    return false
  }
}

function setBridgeBusy(name: string, busy: boolean): void {
  const next = new Set(busyBridges.value)
  if (busy) next.add(name)
  else next.delete(name)
  busyBridges.value = next
}

/** Enable/Disable/Reload one bridge, then re-read the list; the bridge stays busy meanwhile. */
async function runBridgeAction(name: string, action: BridgeAction): Promise<void> {
  const calls = { enable: api.enableMCPBridge, disable: api.disableMCPBridge, reload: api.reloadMCPBridge }
  actionError.value = null
  setBridgeBusy(name, true)
  try {
    await calls[action](name)
    // The action took effect; only the list read-back failed, so say that rather than show a stale list as current.
    if (!(await fetchBridges())) actionError.value = t('tools.admin.mCPTool.refreshFailed', { name })
  } catch (e) {
    logger.error(`MCP bridge ${action} failed:`, e)
    const message = e instanceof Error ? e.message : String(e)
    actionError.value = t('tools.admin.mCPTool.actionFailed', { name, message })
  } finally {
    setBridgeBusy(name, false)
  }
}

/** Resolves false when every list read failed, so the poller counts the tick as a failure. */
async function refreshData(): Promise<boolean> {
  isRefreshing.value = true
  loading.value = true
  loadError.value = null

  // Issue #986: if the backend TCP connection hangs past the axios timeout, force-clear loading after 20 s.
  if (loadingTimeoutId) clearTimeout(loadingTimeoutId)
  loadingTimeoutId = setTimeout(() => {
    if (loading.value) {
      loading.value = false
      isRefreshing.value = false
      loadError.value = 'AutoBot backend did not respond in time. Is it reachable?'
    }
  }, 20000)

  let anyLoaded = false
  try {
    // Fetch bridges, tools, stats in parallel — fast endpoints.
    // Health check is slow (checks all 10 bridges, ~60s) — load it
    // in the background so it doesn't block the loading state. (#986)
    const results = await Promise.all([fetchBridges(), fetchTools(), fetchStats()])
    anyLoaded = results.some(Boolean)
    lastUpdated.value = new Date()
  } finally {
    if (loadingTimeoutId) {
      clearTimeout(loadingTimeoutId)
      loadingTimeoutId = null
    }
    loading.value = false
    isRefreshing.value = false
  }
  // Load health data after UI is visible
  fetchHealth()
  return anyLoaded
}

const { t } = useI18n()

// #19482: the shared dashboard policy (stop on unmount and after repeated failures, paused alert)
const refreshPoller = useDashboardPoller(async () => {
  throwUnlessLoaded(await refreshData())
}, REFRESH_INTERVAL_MS)

onMounted(() => refreshPoller.start(''))

onUnmounted(() => {
  if (loadingTimeoutId) clearTimeout(loadingTimeoutId)
})
</script>

<template>
  <div class="p-6">
    <PollingPausedAlert :poller="refreshPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" class="mb-6" @retry="refreshPoller.start('')" />
    <p class="mb-4 text-right"><router-link to="/settings/admin/mcp-servers" class="text-sm text-autobot-text-link" data-testid="mcp-external-link">{{ $t('tools.admin.mCPTool.externalServersLink') }}</router-link></p>
    <!-- Overview Cards -->
    <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
      <!-- Total Tools Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 border-l-4 border-l-autobot-primary">
        <div class="flex items-center justify-between">
          <div>
            <h3 class="text-sm font-medium text-autobot-text-tertiary uppercase">{{ $t('tools.admin.mCPTool.totalMCPTools') }}</h3>
            <p class="mt-2 text-3xl font-bold text-autobot-text-primary">{{ stats.total_tools || 0 }}</p>
            <p class="mt-1 text-sm text-autobot-text-secondary">{{ $t('tools.admin.mCPTool.acrossValue0Bridges', { value0: stats.total_bridges || 0 }) }}</p>
          </div>
          <svg class="w-8 h-8 text-autobot-text-link" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z" />
          </svg>
        </div>
      </div>

      <!-- Healthy Bridges Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 border-l-4 border-l-autobot-success">
        <div class="flex items-center justify-between">
          <div>
            <h3 class="text-sm font-medium text-autobot-text-tertiary uppercase">{{ $t('tools.admin.mCPTool.healthyBridges') }}</h3>
            <p class="mt-2 text-3xl font-bold text-autobot-text-primary">
              {{ stats.healthy_bridges || 0 }}/{{ stats.total_bridges || 0 }}
            </p>
            <p class="mt-1 text-sm" :class="bridgeHealthClass">
              {{ bridgeHealthText }}
            </p>
          </div>
          <svg class="w-8 h-8 text-autobot-success" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4.318 6.318a4.5 4.5 0 000 6.364L12 20.364l7.682-7.682a4.5 4.5 0 00-6.364-6.364L12 7.636l-1.318-1.318a4.5 4.5 0 00-6.364 0z" />
          </svg>
        </div>
      </div>

      <!-- Last Updated Card -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 border-l-4 border-l-autobot-border-strong">
        <div class="flex items-center justify-between">
          <div>
            <h3 class="text-sm font-medium text-autobot-text-tertiary uppercase">{{ $t('tools.admin.mCPTool.lastUpdated') }}</h3>
            <p class="mt-2 text-lg font-bold text-autobot-text-primary">{{ lastUpdatedTime }}</p>
            <button
              @click="refreshPoller.start('')"
              class="mt-2 text-sm text-autobot-text-primary flex items-center gap-1"
              :disabled="isRefreshing"
            >
              <svg class="w-4 h-4" :class="{ 'animate-spin': isRefreshing }" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
              </svg>
              {{ $t('tools.admin.mCPTool.refreshNow') }}
            </button>
          </div>
          <svg class="w-8 h-8 text-autobot-text-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
        </div>
      </div>
    </div>

    <!-- Tabs -->
    <div class="mb-6 border-b border-autobot-border">
      <nav class="-mb-px flex space-x-8">
        <button
          @click="activeTab = 'bridges'"
          :class="[
            'whitespace-nowrap py-4 px-1 border-b-2 font-medium text-sm',
            activeTab === 'bridges'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          <svg class="w-4 h-4 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10" />
          </svg>
          {{ $t('tools.admin.mCPTool.mCPBridges') }}
        </button>
        <button
          @click="activeTab = 'tools'"
          :class="[
            'whitespace-nowrap py-4 px-1 border-b-2 font-medium text-sm',
            activeTab === 'tools'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          <svg class="w-4 h-4 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
          </svg>
          {{ $t('tools.admin.mCPTool.availableTools') }}
        </button>
        <button
          @click="activeTab = 'health'"
          :class="[
            'whitespace-nowrap py-4 px-1 border-b-2 font-medium text-sm',
            activeTab === 'health'
              ? 'border-autobot-primary text-autobot-primary'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          <svg class="w-4 h-4 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4.318 6.318a4.5 4.5 0 000 6.364L12 20.364l7.682-7.682a4.5 4.5 0 00-6.364-6.364L12 7.636l-1.318-1.318a4.5 4.5 0 00-6.364 0z" />
          </svg>
          {{ $t('tools.admin.mCPTool.healthStatus') }}
        </button>
      </nav>
    </div>

    <!-- Loading State -->
    <div v-if="loading" class="text-center py-12">
      <svg class="animate-spin w-8 h-8 mx-auto text-autobot-primary" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
      </svg>
      <p class="mt-4 text-autobot-text-secondary">{{ $t('tools.admin.mCPTool.loadingMCPData') }}</p>
    </div>

    <!-- Error State (#986) -->
    <div v-else-if="loadError" class="text-center py-12">
      <svg class="w-12 h-12 mx-auto text-autobot-error" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
      </svg>
      <p class="mt-4 text-autobot-error font-medium">{{ loadError }}</p>
      <button
        @click="refreshPoller.start('')"
        class="mt-4 px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover text-sm"
      >
        {{ $t('tools.admin.mCPTool.retry') }}
      </button>
    </div>

    <!-- Bridges Tab -->
    <div v-else-if="activeTab === 'bridges'">
      <BaseAlert v-if="actionError" variant="error" class="mb-4" :message="actionError" />
      <div v-if="bridges.length === 0" class="text-center py-12">
        <svg class="w-12 h-12 mx-auto text-autobot-warning" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
        </svg>
        <p class="mt-4 text-autobot-text-secondary">{{ $t('tools.admin.mCPTool.noMCPBridgesFound') }}</p>
      </div>

      <div v-else class="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div
          v-for="bridge in bridges"
          :key="bridge.name"
          class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 border-l-4"
          :class="getBorderClass(bridge.status)"
        >
          <div class="flex items-start justify-between mb-4">
            <div class="flex-1">
              <h3 class="text-lg font-bold text-autobot-text-primary flex items-center gap-2">
                {{ bridge.name }}
                <span class="px-2 py-1 text-xs font-medium rounded-full" :class="getStatusClass(bridge.status)">
                  {{ bridge.status }}
                </span>
                <span
                  v-if="!bridge.enabled"
                  class="px-2 py-1 text-xs rounded-full bg-autobot-pill-idle-bg text-autobot-pill-idle-fg"
                >
                  {{ $t('tools.admin.mCPTool.disabled') }}
                </span>
              </h3>
              <p class="text-sm text-autobot-text-secondary mt-1">{{ bridge.description }}</p>
            </div>
          </div>

          <div class="grid grid-cols-2 gap-4 mb-4">
            <div>
              <p class="text-xs text-autobot-text-tertiary uppercase">{{ $t('tools.admin.mCPTool.tools') }}</p>
              <p class="text-2xl font-bold text-autobot-text-primary">{{ bridge.tool_count }}</p>
            </div>
            <div>
              <p class="text-xs text-autobot-text-tertiary uppercase">{{ $t('tools.admin.mCPTool.features') }}</p>
              <p class="text-2xl font-bold text-autobot-text-primary">{{ bridge.features?.length || 0 }}</p>
            </div>
          </div>

          <div class="mb-4">
            <p class="text-xs font-medium text-autobot-text-secondary mb-2">{{ $t('tools.admin.mCPTool.fEATURES') }}</p>
            <div class="flex flex-wrap gap-1">
              <span
                v-for="feature in bridge.features"
                :key="feature"
                class="px-2 py-1 text-xs bg-autobot-illus-1-tint text-autobot-text-primary rounded-sm"
              >
                {{ feature }}
              </span>
            </div>
          </div>

          <div class="mt-4 pt-4 border-t border-autobot-border">
            <p class="text-xs text-autobot-text-tertiary">{{ $t('tools.admin.mCPTool.eNDPOINT') }}</p>
            <code class="text-xs text-autobot-text-secondary bg-autobot-bg-tertiary px-2 py-1 rounded-sm">
              {{ bridge.endpoint }}
            </code>
          </div>

          <BaseAlert v-if="bridge.error" variant="error" class="mt-4" :message="bridge.error" />
          <div class="mt-4 flex flex-wrap gap-2">
            <BaseButton
              v-if="!bridge.enabled"
              size="sm" variant="success"
              :loading="busyBridges.has(bridge.name)"
              @click="runBridgeAction(bridge.name, 'enable')"
            >{{ $t('tools.admin.mCPTool.enable') }}</BaseButton>
            <BaseButton
              v-else
              size="sm" variant="secondary"
              :loading="busyBridges.has(bridge.name)"
              @click="runBridgeAction(bridge.name, 'disable')"
            >{{ $t('tools.admin.mCPTool.disable') }}</BaseButton>
            <BaseButton
              size="sm" variant="outline"
              :disabled="busyBridges.has(bridge.name)"
              @click="runBridgeAction(bridge.name, 'reload')"
            >{{ $t('tools.admin.mCPTool.reload') }}</BaseButton>
          </div>
        </div>
      </div>
    </div>

    <!-- Tools Tab -->
    <div v-else-if="activeTab === 'tools'">
      <div v-if="tools.length === 0" class="text-center py-12">
        <svg class="w-12 h-12 mx-auto text-autobot-warning" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
        </svg>
        <p class="mt-4 text-autobot-text-secondary">{{ $t('tools.admin.mCPTool.noMCPToolsFound') }}</p>
      </div>

      <div v-else>
        <!-- Search -->
        <div class="mb-4">
          <input
            v-model="toolFilter"
            type="text"
            :placeholder="$t('tools.admin.mCPTool.searchTools')"
            class="w-full px-4 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
          />
        </div>

        <!-- Tools List -->
        <div class="space-y-3">
          <div
            v-for="tool in filteredTools"
            :key="tool.name"
            class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-5 hover:shadow-md transition-shadow"
          >
            <div class="flex items-start justify-between mb-3">
              <div class="flex-1">
                <h4 class="text-base font-bold text-autobot-text-primary flex items-center gap-2">
                  <svg class="w-4 h-4 text-autobot-text-link" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                  </svg>
                  {{ tool.name }}
                </h4>
                <p class="text-sm text-autobot-text-secondary mt-1">{{ tool.description }}</p>
              </div>
              <button
                @click="toggleToolSchema(tool.name)"
                class="px-3 py-1 text-xs bg-autobot-bg-tertiary hover:bg-autobot-bg-active rounded-sm flex items-center gap-1"
              >
                <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    stroke-width="2"
                    :d="expandedTools.has(tool.name) ? 'M5 15l7-7 7 7' : 'M19 9l-7 7-7-7'"
                  />
                </svg>
                {{ $t('tools.admin.mCPTool.schema') }}
              </button>
            </div>

            <div class="flex items-center gap-4 text-xs text-autobot-text-secondary mb-3">
              <span class="flex items-center gap-1">
                {{ $t('tools.admin.mCPTool.bridge') }} <strong class="text-autobot-text-primary">{{ tool.bridge }}</strong>
              </span>
              <span class="flex items-center gap-1">
                <code class="text-xs bg-autobot-bg-tertiary px-2 py-0.5 rounded-sm">{{ tool.endpoint }}</code>
              </span>
            </div>

            <div v-if="expandedTools.has(tool.name)" class="mt-4 pt-4 border-t border-autobot-border">
              <p class="text-xs font-medium text-autobot-text-secondary mb-2">{{ $t('tools.admin.mCPTool.iNPUTSCHEMA') }}</p>
              <pre class="bg-autobot-bg-tertiary text-autobot-success p-4 rounded-sm text-xs overflow-x-auto">{{ JSON.stringify(tool.input_schema, null, 2) }}</pre>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Health Tab -->
    <div v-else-if="activeTab === 'health'">
      <!-- Overall Health Status -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 mb-6">
        <div class="flex items-center justify-between">
          <div>
            <h3 class="text-lg font-bold text-autobot-text-primary">{{ $t('tools.admin.mCPTool.overallMCPSystemHealth') }}</h3>
            <p class="text-sm text-autobot-text-secondary mt-1">{{ healthData.timestamp }}</p>
          </div>
          <span class="px-4 py-2 text-lg font-bold rounded-full" :class="getStatusClass(healthData.status)">
            {{ healthData.status }}
          </span>
        </div>
      </div>

      <!-- Individual Bridge Health Checks -->
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div
          v-for="check in healthData.checks"
          :key="check.bridge"
          class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-5"
        >
          <div class="flex items-start justify-between mb-3">
            <h4 class="text-base font-bold text-autobot-text-primary">{{ check.bridge }}</h4>
            <span class="px-2 py-1 text-xs font-medium rounded-full" :class="getStatusClass(check.status)">
              {{ check.status }}
            </span>
          </div>

          <div class="grid grid-cols-2 gap-4">
            <div>
              <p class="text-xs text-autobot-text-tertiary">{{ $t('tools.admin.mCPTool.responseTime') }}</p>
              <p class="text-lg font-bold text-autobot-text-primary">{{ check.response_time_ms }}ms</p>
            </div>
            <div v-if="check.tool_count">
              <p class="text-xs text-autobot-text-tertiary">{{ $t('tools.admin.mCPTool.toolsAvailable') }}</p>
              <p class="text-lg font-bold text-autobot-text-primary">{{ check.tool_count }}</p>
            </div>
          </div>

          <BaseAlert v-if="check.error" variant="error" size="compact" class="mt-3" :message="check.error" />
        </div>
      </div>
    </div>
  </div>
</template>
