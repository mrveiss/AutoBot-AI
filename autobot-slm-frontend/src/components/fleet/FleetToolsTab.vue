// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, BaseSpinner, Icon } from '@autobot/ui'
/**
 * FleetToolsTab - Fleet tools as a tab component
 *
 * Provides diagnostic and management tools for fleet operations.
 * Extracted from ToolsView for use as a tab in Fleet Overview.
 *
 * Related to Issue #729.
 * Refactored in Issue #737 Phase 2: Removed duplicate tools (Network Test,
 * Health Check, Service Manager) that overlap with NodeCard/Panel functionality.
 */

import { useI18n } from 'vue-i18n'
import { useNodeServices } from '@/composables/useNodeServices'
import { useFleetTools } from '@/composables/useFleetTools'

// #15665: every user-visible string goes through i18n -- the same keys ToolsView
// uses, since this tab was extracted from it. The tool logic both offer lives in
// useFleetTools rather than in a second copy here.
const { t } = useI18n()

// Tool definitions - reduced to 3 unique tools per Issue #737
// Removed: network-test (use NodeCard "Test"), health-check (use NodeLifecyclePanel),
//          service-restart (use NodeServicesPanel)
const tools = [
  {
    id: 'log-viewer',
    name: t('toolsView.logViewer'),
    description: t('toolsView.logViewerDescription'),
    icon: 'file-alt' as const,
    available: true,
  },
  {
    id: 'redis-cli',
    name: t('toolsView.redisCli'),
    description: t('toolsView.redisCliDescription'),
    icon: 'database' as const,
    available: true,
  },
  {
    id: 'ansible-runner',
    name: t('fleet.fleetToolsTab.commandRunner'),
    description: t('fleet.fleetToolsTab.commandRunnerDescription'),
    icon: 'terminal' as const,
    available: true,
  },
]

const {
  activeTool,
  loading,
  error,
  result,
  selectedNode,
  selectedService,
  redisCommand,
  shellCommand,
  logLines,
  nodes,
  selectTool,
  closeTool,
  requireInput,
  runTool,
  runRedisCommand,
  runShellCommand,
} = useFleetTools()

// Node services composable for log viewer (Issue #737)
const nodeServices = useNodeServices(selectedNode)

// Log viewer using useNodeServices composable (Issue #737). A failed fetch
// rethrows (#15620), so runTool shows it instead of "No logs available".
async function getServiceLogs(): Promise<void> {
  if (!requireInput(!!selectedNode.value && !!selectedService.value, 'toolsView.pleaseSelectANodeAndService')) return
  await runTool(
    async () => (await nodeServices.getLogs(selectedService.value, logLines.value)) || t('toolsView.noLogsAvailable'),
    'toolsView.failedToFetchLogs',
  )
}
</script>

<template>
  <div>
    <!-- Info Banner -->
    <div class="mb-6 flex items-center gap-2 text-sm text-autobot-text-secondary bg-autobot-bg-secondary rounded-lg p-3 border border-autobot-border">
      <Icon name="server" size="sm" />
      <span>{{ $t('fleet.fleetToolsTab.countNodesAvailableForFleetOperations', { count: nodes.length }) }}</span>
    </div>

    <!-- Tools Grid -->
    <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 mb-6">
      <button
        v-for="tool in tools"
        :key="tool.id"
        @click="selectTool(tool.id)"
        :disabled="!tool.available"
        :class="[
          'bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 text-left transition-all',
          tool.available
            ? 'hover:shadow-md hover:border-autobot-primary-light cursor-pointer'
            : 'opacity-50 cursor-not-allowed',
          activeTool === tool.id ? 'ring-2 ring-autobot-primary border-autobot-primary' : ''
        ]"
      >
        <div class="flex items-start gap-4">
          <div class="flex p-3 bg-autobot-primary-bg rounded-lg">
            <Icon :name="tool.icon" size="lg" class="text-autobot-primary" />
          </div>
          <div>
            <h3 class="font-medium text-autobot-text-primary">{{ tool.name }}</h3>
            <p class="text-sm text-autobot-text-tertiary mt-1">{{ tool.description }}</p>
          </div>
        </div>
      </button>
    </div>

    <!-- Tool Interface Panel -->
    <div v-if="activeTool" class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border">
      <!-- Panel Header -->
      <div class="flex items-center justify-between px-6 py-4 border-b border-autobot-border">
        <h2 class="text-lg font-semibold text-autobot-text-primary">
          {{ tools.find(t => t.id === activeTool)?.name }}
        </h2>
        <button
          @click="closeTool"
          class="flex p-2 text-autobot-text-tertiary hover:text-autobot-text-secondary hover:bg-autobot-bg-hover rounded-lg transition-colors"
          :aria-label="$t('fleet.fleetToolsTab.closeToolPanel')"
        >
          <Icon name="times" />
        </button>
      </div>

      <!-- Panel Content -->
      <div class="p-6">
        <!-- Log Viewer Tool -->
        <div v-if="activeTool === 'log-viewer'" class="space-y-4">
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('fleet.fleetToolsTab.selectNode') }}</label>
              <select
                v-model="selectedNode"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
              >
                <option value="">{{ $t('fleet.fleetToolsTab.selectANode') }}</option>
                <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                  {{ node.hostname }} ({{ node.ip_address }})
                </option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('fleet.fleetToolsTab.serviceName') }}</label>
              <input
                type="text"
                v-model="selectedService"
                :placeholder="$t('fleet.fleetToolsTab.eGAutobotAgent')"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
              />
            </div>
            <div>
              <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('fleet.fleetToolsTab.lines') }}</label>
              <select
                v-model="logLines"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
              >
                <option :value="50">{{ $t('fleet.fleetToolsTab.50Lines') }}</option>
                <option :value="100">{{ $t('fleet.fleetToolsTab.100Lines') }}</option>
                <option :value="200">{{ $t('fleet.fleetToolsTab.200Lines') }}</option>
                <option :value="500">{{ $t('fleet.fleetToolsTab.500Lines') }}</option>
              </select>
            </div>
          </div>
          <button
            @click="getServiceLogs"
            :disabled="loading || !selectedNode || !selectedService"
            class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 flex items-center gap-2"
          >
            <BaseSpinner v-if="loading" size="sm" />
            {{ loading ? $t('fleet.fleetToolsTab.fetching') : $t('fleet.fleetToolsTab.getLogs') }}
          </button>
        </div>

        <!-- Redis CLI Tool -->
        <div v-else-if="activeTool === 'redis-cli'" class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('fleet.fleetToolsTab.redisCommand') }}</label>
            <input
              type="text"
              v-model="redisCommand"
              :placeholder="$t('fleet.fleetToolsTab.eGPINGINFOKEYS')"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary font-mono"
            />
          </div>
          <p class="text-xs text-autobot-text-tertiary">
            {{ $t('fleet.fleetToolsTab.commandWillBeExecuted') }}
          </p>
          <button
            @click="runRedisCommand"
            :disabled="loading || !redisCommand"
            class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 flex items-center gap-2"
          >
            <BaseSpinner v-if="loading" size="sm" />
            {{ loading ? $t('fleet.fleetToolsTab.executing') : $t('fleet.fleetToolsTab.execute') }}
          </button>
        </div>

        <!-- Command Runner Tool -->
        <div v-else-if="activeTool === 'ansible-runner'" class="space-y-4">
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('fleet.fleetToolsTab.selectNode') }}</label>
              <select
                v-model="selectedNode"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
              >
                <option value="">{{ $t('fleet.fleetToolsTab.selectANode') }}</option>
                <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                  {{ node.hostname }} ({{ node.ip_address }})
                </option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('fleet.fleetToolsTab.command') }}</label>
              <input
                type="text"
                v-model="shellCommand"
                :placeholder="$t('fleet.fleetToolsTab.eGUptimeDfHFree')"
                class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary font-mono"
              />
            </div>
          </div>
          <p class="text-xs text-autobot-text-tertiary">
            {{ $t('fleet.fleetToolsTab.runShellCommandsOn') }}
          </p>
          <button
            @click="runShellCommand"
            :disabled="loading || !selectedNode || !shellCommand"
            class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 flex items-center gap-2"
          >
            <BaseSpinner v-if="loading" size="sm" />
            {{ loading ? $t('fleet.fleetToolsTab.running') : $t('fleet.fleetToolsTab.runCommand') }}
          </button>
        </div>

        <!-- Error Message -->
        <BaseAlert v-if="error" variant="error" class="mt-4" :message="error" />

        <!-- Result Output -->
        <div v-if="result" class="mt-4">
          <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('fleet.fleetToolsTab.output') }}</label>
          <pre class="p-4 bg-autobot-bg-tertiary text-autobot-text-primary rounded-lg overflow-auto max-h-96 text-sm font-mono whitespace-pre-wrap">{{ result }}</pre>
        </div>
      </div>
    </div>
  </div>
</template>
