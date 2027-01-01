<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * ToolsView - Infrastructure management tools
 *
 * Provides diagnostic and management tools for fleet operations.
 * Integrated into SLM as per Issue #729.
 *
 * Issue #754: Added aria-hidden on decorative icons, aria-label on
 * tool buttons, for/id on form labels, role="alert" on errors,
 * role="region" on output, aria-label on close button,
 * accessible labels on action buttons.
 */

import { onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useFleetStore } from '@/stores/fleet'
import { slmApiClient } from '@/utils/ApiClient'
import { REMOTE_EXEC_TIMEOUT_MS } from '@/constants/api-timeouts'
import { useNodeServices } from '@/composables/useNodeServices'
import { useFleetTools } from '@/composables/useFleetTools'

const fleetStore = useFleetStore()
const { t } = useI18n()

// Tool definitions - all tools integrated into SLM (Issue #729)
const tools = [
  {
    id: 'network-test',
    name: t('toolsView.networkConnectivityTest'),
    description: t('toolsView.networkConnectivityTestDescription'),
    icon: 'network',
    available: true,
  },
  {
    id: 'redis-cli',
    name: t('toolsView.redisCli'),
    description: t('toolsView.redisCliDescription'),
    icon: 'database',
    available: true,
  },
  {
    id: 'service-restart',
    name: t('toolsView.serviceManager'),
    description: t('toolsView.serviceManagerDescription'),
    icon: 'refresh',
    available: true,
  },
  {
    id: 'log-viewer',
    name: t('toolsView.logViewer'),
    description: t('toolsView.logViewerDescription'),
    icon: 'document',
    available: true,
  },
  {
    id: 'health-check',
    name: t('toolsView.deepHealthCheck'),
    description: t('toolsView.deepHealthCheckDescription'),
    icon: 'heart',
    available: true,
  },
  {
    id: 'ansible-runner',
    name: t('toolsView.ansibleAdHoc'),
    description: t('toolsView.ansibleAdHocDescription'),
    icon: 'terminal',
    available: true,
  },
]

// #16704: the shared implementation, not a second copy of it. This view is
// the one FleetToolsTab was extracted FROM, and #16239's consolidation onto
// useFleetTools lost this file to a merge-conflict reconciliation in #16702.
// The composable's own names are kept where they match; the two this view
// has always called something else are renamed here rather than in the
// composable, so FleetToolsTab is untouched.
const {
  activeTool,
  loading,
  error,
  result,
  selectedNode,
  selectedService,
  redisCommand,
  shellCommand: ansibleCommand,
  logLines,
  nodes,
  selectedNodeDetails,
  selectTool,
  closeTool,
  requireInput,
  runTool,
  runRedisCommand,
  runShellCommand: runAnsibleCommand,
} = useFleetTools()

// Shared with FleetToolsTab (#16256): one fetch path, one set of failure
// semantics for the node's service journal, instead of a second direct call.
const nodeServices = useNodeServices(selectedNode)

// What this view alone offers, built on the shared `runTool`/`requireInput`
// primitives -- the network test, the health check and the service actions.
// Each one keeps its own request and its own message keys; what they no
// longer keep is a private copy of the loading/error/result lifecycle.

async function runNetworkTest(): Promise<void> {
  if (!requireInput(!!selectedNode.value, 'toolsView.pleaseSelectANode')) return
  await runTool(async () => {
    // `rawRequest` (not `post`) keeps the `err.detail` error body this panel
    // renders. The client contributes the base URL, the bearer, the 401
    // handler, and the timeout: every tool here opens an SSH session to a
    // fleet node, so they take the long remote-exec budget rather than the
    // client's 30s default, which would abort a command that completes fine
    // today (#13140).
    const response = await slmApiClient.rawRequest('/nodes/test-connection', {
      method: 'POST',
      timeout: REMOTE_EXEC_TIMEOUT_MS,
      body: {
        ip_address: selectedNodeDetails.value?.ip_address,
        // Left out when the node has none, so the backend's configured default applies (#23436).
        ssh_user: selectedNodeDetails.value?.ssh_user || undefined,
        ssh_port: selectedNodeDetails.value?.ssh_port || undefined,
        auth_method: selectedNodeDetails.value?.auth_method || 'key',
      },
    })

    if (!response.ok) {
      const err = await response.json()
      throw new Error(err.detail || t('toolsView.connectionTestFailed'))
    }

    const data = await response.json()
    return data.success
      ? t('toolsView.connectionSuccessfulResult', {
          hostname: data.hostname || t('toolsView.unknown'),
          os: data.os_info || t('toolsView.unknown'),
          latency: data.latency_ms || 'N/A',
        })
      : t('toolsView.connectionFailed', { error: data.error || 'Unknown error' })
  }, 'toolsView.testFailed')
}

async function runHealthCheck(): Promise<void> {
  if (!requireInput(!!selectedNode.value, 'toolsView.pleaseSelectANode')) return
  await runTool(async () => {
    const response = await slmApiClient.rawRequest(
      `/nodes/${selectedNode.value}/health`,
      { timeout: REMOTE_EXEC_TIMEOUT_MS }
    )

    if (!response.ok) {
      throw new Error(t('toolsView.healthCheckFailed'))
    }

    const data = await response.json()
    return t('toolsView.healthCheckResult', {
      status: data.status || t('toolsView.unknown'),
      cpu: data.cpu_percent?.toFixed(1) || 'N/A',
      memory: data.memory_percent?.toFixed(1) || 'N/A',
      disk: data.disk_percent?.toFixed(1) || 'N/A',
      lastHeartbeat: data.last_heartbeat || 'N/A',
      services: (data.services || []).map((s: { name: string; status: string }) => `  - ${s.name}: ${s.status}`).join('\n') || `  ${t('toolsView.noServicesFound')}`,
    })
  }, 'toolsView.healthCheckFailed')
}

// A failed fetch rethrows (#15620), so runTool shows it instead of
// "No logs available" -- the same shape FleetToolsTab already uses.
async function getServiceLogs(): Promise<void> {
  if (!requireInput(!!selectedNode.value && !!selectedService.value, 'toolsView.pleaseSelectANodeAndService')) return
  await runTool(
    async () => (await nodeServices.getLogs(selectedService.value, logLines.value)) || t('toolsView.noLogsAvailable'),
    'toolsView.failedToFetchLogs',
  )
}

async function serviceAction(action: 'start' | 'stop' | 'restart'): Promise<void> {
  if (!requireInput(!!selectedNode.value && !!selectedService.value, 'toolsView.pleaseSelectANodeAndService')) return
  await runTool(async () => {
    try {
      const response = await slmApiClient.rawRequest(
        `/nodes/${selectedNode.value}/services/${selectedService.value}/${action}`,
        { method: 'POST', timeout: REMOTE_EXEC_TIMEOUT_MS }
      )

      if (!response.ok) {
        const err = await response.json()
        throw new Error(err.detail || t('toolsView.failedTo', { action }))
      }

      const data = await response.json()
      return data.success
        ? t('toolsView.serviceActionSuccessful', { action, message: data.message || '' })
        : t('toolsView.serviceActionFailed', { action, message: data.message || 'Unknown error' })
    } catch (e) {
      // This view's fallback message interpolates {action}; `runTool`'s
      // fallback key cannot take a parameter. Normalising a non-Error throw
      // here keeps the message identical to the pre-#16704 behaviour.
      throw e instanceof Error ? e : new Error(t('toolsView.failedTo', { action }))
    }
  }, 'toolsView.failedTo')
}

// Load nodes on mount
onMounted(async () => {
  await fleetStore.fetchNodes().catch(() => {}) // the shell tells the failure
})
</script>

<template>
  <div class="h-full flex flex-col overflow-hidden">
    <!-- Content (no header - parent ToolsLayout provides it) -->
    <div class="flex-1 overflow-auto p-6">
      <!-- Info Banner -->
      <div class="mb-6 flex items-center gap-2 text-sm text-autobot-text-secondary bg-autobot-bg-secondary rounded-lg p-3 border border-autobot-border" role="status">
        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 12h14M5 12a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v4a2 2 0 01-2 2M5 12a2 2 0 00-2 2v4a2 2 0 002 2h14a2 2 0 002-2v-4a2 2 0 00-2-2" />
        </svg>
        <span>{{ $t('toolsView.nodesAvailableForFleet', { count: nodes.length }) }}</span>
      </div>
      <!-- Tools Grid -->
      <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 mb-6" role="group" :aria-label="$t('toolsView.availableToolsAria')">
        <button
          v-for="tool in tools"
          :key="tool.id"
          @click="selectTool(tool.id)"
          :disabled="!tool.available"
          :aria-label="$t('toolsView.toolAria', { name: tool.name, description: tool.description })"
          :aria-pressed="activeTool === tool.id"
          :class="[
            'bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 text-left transition-all',
            tool.available
              ? 'hover:shadow-md hover:border-autobot-primary-light cursor-pointer'
              : 'opacity-50 cursor-not-allowed',
            activeTool === tool.id ? 'ring-2 ring-autobot-primary border-autobot-primary' : ''
          ]"
        >
          <div class="flex items-start gap-4">
            <div class="p-3 bg-autobot-primary-bg rounded-lg" aria-hidden="true">
              <!-- Network icon -->
              <svg v-if="tool.icon === 'network'" class="w-6 h-6 text-autobot-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 12a9 9 0 01-9 9m9-9a9 9 0 00-9-9m9 9H3m9 9a9 9 0 01-9-9m9 9c1.657 0 3-4.03 3-9s-1.343-9-3-9m0 18c-1.657 0-3-4.03-3-9s1.343-9 3-9m-9 9a9 9 0 019-9" />
              </svg>
              <!-- Database icon -->
              <svg v-else-if="tool.icon === 'database'" class="w-6 h-6 text-autobot-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4m0 5c0 2.21-3.582 4-8 4s-8-1.79-8-4" />
              </svg>
              <!-- Refresh icon -->
              <svg v-else-if="tool.icon === 'refresh'" class="w-6 h-6 text-autobot-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
              </svg>
              <!-- Document icon -->
              <svg v-else-if="tool.icon === 'document'" class="w-6 h-6 text-autobot-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
              <!-- Heart icon -->
              <svg v-else-if="tool.icon === 'heart'" class="w-6 h-6 text-autobot-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4.318 6.318a4.5 4.5 0 000 6.364L12 20.364l7.682-7.682a4.5 4.5 0 00-6.364-6.364L12 7.636l-1.318-1.318a4.5 4.5 0 00-6.364 0z" />
              </svg>
              <!-- Terminal icon -->
              <svg v-else-if="tool.icon === 'terminal'" class="w-6 h-6 text-autobot-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 9l3 3-3 3m5 0h3M5 20h14a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
              </svg>
            </div>
            <div>
              <h3 class="font-medium text-autobot-text-primary">{{ tool.name }}</h3>
              <p class="text-sm text-autobot-text-tertiary mt-1">{{ tool.description }}</p>
            </div>
          </div>
        </button>
      </div>

      <!-- Tool Interface Panel -->
      <div v-if="activeTool" class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border" role="region" :aria-label="tools.find(tool => tool.id === activeTool)?.name || $t('toolsView.toolPanelFallback')">
        <!-- Panel Header -->
        <div class="flex items-center justify-between px-6 py-4 border-b border-autobot-border">
          <h2 class="text-lg font-semibold text-autobot-text-primary">
            {{ tools.find(tool => tool.id === activeTool)?.name }}
          </h2>
          <button
            @click="closeTool"
            class="p-2 text-autobot-text-tertiary hover:text-autobot-text-secondary hover:bg-autobot-bg-hover rounded-lg transition-colors"
            :aria-label="$t('toolsView.closeToolPanelAria')"
          >
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        <!-- Panel Content -->
        <div class="p-6">
          <!-- Network Test Tool -->
          <div v-if="activeTool === 'network-test'" class="space-y-4">
            <div>
              <label for="net-test-node" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.selectNode') }}</label>
              <select
                id="net-test-node"
                v-model="selectedNode"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
              >
                <option value="">{{ $t('toolsView.selectANode') }}</option>
                <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                  {{ node.hostname }} ({{ node.ip_address }})
                </option>
              </select>
            </div>
            <button
              @click="runNetworkTest"
              :disabled="loading || !selectedNode"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong flex items-center gap-2"
            >
              <svg v-if="loading" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24" aria-hidden="true">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
              </svg>
              {{ loading ? $t('toolsView.testing') : $t('toolsView.runTest') }}
            </button>
          </div>

          <!-- Health Check Tool -->
          <div v-else-if="activeTool === 'health-check'" class="space-y-4">
            <div>
              <label for="health-check-node" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.selectNode') }}</label>
              <select
                id="health-check-node"
                v-model="selectedNode"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
              >
                <option value="">{{ $t('toolsView.selectANode') }}</option>
                <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                  {{ node.hostname }} ({{ node.ip_address }})
                </option>
              </select>
            </div>
            <button
              @click="runHealthCheck"
              :disabled="loading || !selectedNode"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong flex items-center gap-2"
            >
              <svg v-if="loading" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24" aria-hidden="true">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
              </svg>
              {{ loading ? $t('toolsView.checking') : $t('toolsView.runHealthCheck') }}
            </button>
          </div>

          <!-- Service Manager Tool -->
          <div v-else-if="activeTool === 'service-restart'" class="space-y-4">
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label for="svc-mgr-node" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.selectNode') }}</label>
                <select
                  id="svc-mgr-node"
                  v-model="selectedNode"
                  class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
                >
                  <option value="">{{ $t('toolsView.selectANode') }}</option>
                  <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                    {{ node.hostname }} ({{ node.ip_address }})
                  </option>
                </select>
              </div>
              <div>
                <label for="svc-mgr-service" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.serviceName') }}</label>
                <input
                  type="text"
                  id="svc-mgr-service"
                  v-model="selectedService"
                  :placeholder="$t('toolsView.placeholderServiceName')"
                  class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
                />
              </div>
            </div>
            <div class="flex gap-2" role="group" :aria-label="$t('toolsView.serviceActionsAria')">
              <button
                @click="serviceAction('start')"
                :disabled="loading || !selectedNode || !selectedService"
                class="px-4 py-2 bg-autobot-success text-(--text-on-success) rounded-lg hover:bg-autobot-success-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong"
                :aria-label="$t('toolsView.startServiceAria', { service: selectedService || 'service' })"
              >
                {{ $t('toolsView.start') }}
              </button>
              <button
                @click="serviceAction('stop')"
                :disabled="loading || !selectedNode || !selectedService"
                class="px-4 py-2 bg-autobot-error-solid text-(--text-on-error) rounded-lg hover:bg-(--color-error-solid-hover) transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong"
                :aria-label="$t('toolsView.stopServiceAria', { service: selectedService || 'service' })"
              >
                {{ $t('toolsView.stop') }}
              </button>
              <button
                @click="serviceAction('restart')"
                :disabled="loading || !selectedNode || !selectedService"
                class="px-4 py-2 bg-autobot-warning text-(--text-on-warning) rounded-lg hover:bg-autobot-warning-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong"
                :aria-label="$t('toolsView.restartServiceAria', { service: selectedService || 'service' })"
              >
                {{ $t('toolsView.restart') }}
              </button>
            </div>
          </div>

          <!-- Log Viewer Tool -->
          <div v-else-if="activeTool === 'log-viewer'" class="space-y-4">
            <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
              <div>
                <label for="log-viewer-node" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.selectNode') }}</label>
                <select
                  id="log-viewer-node"
                  v-model="selectedNode"
                  class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
                >
                  <option value="">{{ $t('toolsView.selectANode') }}</option>
                  <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                    {{ node.hostname }} ({{ node.ip_address }})
                  </option>
                </select>
              </div>
              <div>
                <label for="log-viewer-service" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.serviceName') }}</label>
                <input
                  type="text"
                  id="log-viewer-service"
                  v-model="selectedService"
                  :placeholder="$t('toolsView.placeholderServiceNameLogViewer')"
                  class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
                />
              </div>
              <div>
                <label for="log-viewer-lines" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.lines') }}</label>
                <select
                  id="log-viewer-lines"
                  v-model="logLines"
                  class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
                >
                  <option :value="50">{{ $t('toolsView.50Lines') }}</option>
                  <option :value="100">{{ $t('toolsView.100Lines') }}</option>
                  <option :value="200">{{ $t('toolsView.200Lines') }}</option>
                  <option :value="500">{{ $t('toolsView.500Lines') }}</option>
                </select>
              </div>
            </div>
            <button
              @click="getServiceLogs"
              :disabled="loading || !selectedNode || !selectedService"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong flex items-center gap-2"
            >
              <svg v-if="loading" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24" aria-hidden="true">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
              </svg>
              {{ loading ? $t('toolsView.fetching') : $t('toolsView.getLogs') }}
            </button>
          </div>

          <!-- Redis CLI Tool -->
          <div v-else-if="activeTool === 'redis-cli'" class="space-y-4">
            <div>
              <label for="redis-command" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.redisCommand') }}</label>
              <input
                type="text"
                id="redis-command"
                v-model="redisCommand"
                :placeholder="$t('toolsView.placeholderRedisCommand')"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary font-mono"
              />
            </div>
            <p class="text-xs text-autobot-text-tertiary">
              {{ $t('toolsView.commandWillBeExecuted') }}
            </p>
            <button
              @click="runRedisCommand"
              :disabled="loading || !redisCommand"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong flex items-center gap-2"
            >
              <svg v-if="loading" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24" aria-hidden="true">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
              </svg>
              {{ loading ? $t('toolsView.executing') : $t('toolsView.execute') }}
            </button>
          </div>

          <!-- Ansible Ad-Hoc Tool -->
          <div v-else-if="activeTool === 'ansible-runner'" class="space-y-4">
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label for="ansible-node" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.selectNode') }}</label>
                <select
                  id="ansible-node"
                  v-model="selectedNode"
                  class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
                >
                  <option value="">{{ $t('toolsView.selectANode') }}</option>
                  <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                    {{ node.hostname }} ({{ node.ip_address }})
                  </option>
                </select>
              </div>
              <div>
                <label for="ansible-command" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.command') }}</label>
                <input
                  type="text"
                  id="ansible-command"
                  v-model="ansibleCommand"
                  :placeholder="$t('toolsView.placeholderAnsibleCommand')"
                  class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary font-mono"
                />
              </div>
            </div>
            <p class="text-xs text-autobot-text-tertiary">
              {{ $t('toolsView.runShellCommandsOn') }}
            </p>
            <button
              @click="runAnsibleCommand"
              :disabled="loading || !selectedNode || !ansibleCommand"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-autobot-border-strong flex items-center gap-2"
            >
              <svg v-if="loading" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24" aria-hidden="true">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
              </svg>
              {{ loading ? $t('toolsView.running') : $t('toolsView.runCommand') }}
            </button>
          </div>

          <!-- Error Message -->
          <BaseAlert v-if="error" variant="error" class="mt-4" :message="error" />

          <!-- Result Output -->
          <div v-if="result" class="mt-4" role="region" :aria-label="$t('toolsView.commandOutputAria')">
            <label for="tool-output" class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('toolsView.output') }}</label>
            <pre id="tool-output" class="p-4 bg-autobot-bg-tertiary text-autobot-text-primary rounded-lg overflow-auto max-h-96 text-sm font-mono whitespace-pre-wrap" role="log">{{ result }}</pre>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
