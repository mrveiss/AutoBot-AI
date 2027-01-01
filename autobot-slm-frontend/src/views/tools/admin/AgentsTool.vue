// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, PollingPausedAlert, createLogger, getEnvPositiveInt, BaseSpinner, Icon, EmptyState } from '@autobot/ui'

const logger = createLogger('AgentsTool')
const REFRESH_INTERVAL_MS = getEnvPositiveInt(import.meta.env, 'VITE_AGENTS_REFRESH_INTERVAL_MS', 30_000)
/**
 * AgentsTool - Agent Registry Manager
 *
 * Manage and monitor AutoBot's AI agent system.
 * Migrated from main AutoBot frontend - Issue #729.
 */

import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { throwIfFailed, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useAutobotApi } from '@/composables/useAutobotApi'
import { useAgentsApi } from '@/composables/useAgentsApi'
import type { AgentOrgStatusItem } from '@/types/agents'
import { joinAgents, statusGroup, summarise, type Agent, type AgentStats } from '@/composables/agentsRoster'

const api = useAutobotApi()
const agentsApi = useAgentsApi()
const { t } = useI18n()

// State
const loading = ref(false)
const error = ref<string | null>(null)

const EMPTY_STATS: AgentStats = { total_agents: 0, active_agents: 0, total_tasks: null, avg_success_rate: null }

const agents = ref<Agent[]>([])
const stats = ref<AgentStats>({ ...EMPTY_STATS })
const selectedAgent = ref<Agent | null>(null)
const filterStatus = ref<string>('all')
const searchQuery = ref('')

// Computed
const filteredAgents = computed(() => {
  let result = agents.value

  if (filterStatus.value !== 'all') {
    result = result.filter(a => statusGroup(a.status) === filterStatus.value)
  }

  if (searchQuery.value) {
    const query = searchQuery.value.toLowerCase()
    result = result.filter(a =>
      a.name.toLowerCase().includes(query) ||
      a.description.toLowerCase().includes(query)
    )
  }

  return result
})

// Methods
function getStatusClass(status: string | null): string {
  switch (statusGroup(status)) {
    case 'active': return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
    case 'idle': return 'bg-autobot-pill-info-bg text-autobot-pill-info-fg'
    case 'error': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    case 'stopped': return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
    default: return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
  }
}

function getStatusDot(status: string | null): string {
  switch (statusGroup(status)) {
    case 'active': return 'bg-autobot-dot-ok'
    case 'idle': return 'bg-autobot-primary'
    case 'error': return 'bg-autobot-dot-bad'
    case 'stopped': return 'bg-autobot-text-tertiary'
    default: return 'bg-autobot-text-tertiary'
  }
}

// The stats are supplementary: a failure there leaves them "not reported" instead of blanking the tab.
async function loadSupplement(): Promise<{ org: AgentOrgStatusItem[]; types: Record<string, string> }> {
  const [org, status] = await Promise.allSettled([agentsApi.getAgentOrgStatus(), agentsApi.getAgentsStatus()])
  if (org.status === 'rejected') logger.error('Failed to load agent stats:', org.reason)
  if (status.status === 'rejected') logger.error('Failed to load agent status:', status.reason)
  const types = Object.fromEntries(
    (status.status === 'fulfilled' ? status.value.available_agents : []).map(a => [a.name, a.type]),
  )
  return { org: org.status === 'fulfilled' ? org.value.agents : [], types }
}

async function loadAgents(): Promise<void> {
  loading.value = true
  error.value = null

  try {
    // Issue #835 - use named function from useAutobotApi
    const [data, supplement] = await Promise.all([agentsApi.getAvailableAgents(), loadSupplement()])
    agents.value = joinAgents(data.agents ?? [], supplement.org, supplement.types)
    stats.value = summarise(agents.value, data.total_agents ?? agents.value.length)
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('tools.admin.agentsTool.loadFailed')
  } finally {
    loading.value = false
  }
}

async function refreshData(): Promise<void> {
  await loadAgents()
}

// The backend has global pause/resume only (#22175 tracks per-agent control), so these act on every agent.
async function pauseAll(): Promise<void> {
  try {
    await api.pauseAgent()
    await loadAgents()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('tools.admin.agentsTool.pauseFailed')
  }
}

async function resumeAll(): Promise<void> {
  try {
    await api.resumeAgent()
    await loadAgents()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('tools.admin.agentsTool.resumeFailed')
  }
}

function formatStat(value: number | null, suffix = ''): string {
  return value === null ? t('tools.admin.agentsTool.notReported') : `${value}${suffix}`
}

function selectAgent(agent: Agent): void {
  selectedAgent.value = selectedAgent.value?.name === agent.name ? null : agent
}

// #19482: the shared dashboard policy (stop on unmount and after repeated failures, paused alert)
const refreshPoller = useDashboardPoller(throwIfFailed(refreshData, error), REFRESH_INTERVAL_MS)

onMounted(() => refreshPoller.start(''))
</script>

<template>
  <div class="p-6">
    <!-- Stats Cards -->
    <div class="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between">
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('tools.admin.agentsTool.totalAgents') }}</p>
            <p class="text-2xl font-bold text-autobot-text-primary">{{ stats.total_agents }}</p>
          </div>
          <div class="p-3 bg-autobot-pill-info-bg rounded-lg flex">
            <Icon name="users" size="lg" class="text-autobot-text-link" />
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between">
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('tools.admin.agentsTool.activeAgents') }}</p>
            <p class="text-2xl font-bold text-autobot-success">{{ stats.active_agents }}</p>
          </div>
          <div class="p-3 bg-autobot-pill-ok-bg rounded-lg flex">
            <Icon name="check-circle" size="lg" class="text-autobot-success" />
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between">
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('tools.admin.agentsTool.tasksCompleted') }}</p>
            <p class="text-2xl font-bold text-autobot-text-primary">{{ formatStat(stats.total_tasks) }}</p>
          </div>
          <div class="p-3 bg-autobot-illus-2-tint rounded-lg flex">
            <Icon name="clipboard-check" size="lg" class="text-autobot-text-primary" />
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between">
          <div>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('tools.admin.agentsTool.successRate') }}</p>
            <p class="text-2xl font-bold text-autobot-text-primary">{{ formatStat(stats.avg_success_rate, '%') }}</p>
          </div>
          <div class="p-3 bg-autobot-pill-warn-bg rounded-lg flex">
            <Icon name="arrow-trend-up" size="lg" class="text-autobot-warning" />
          </div>
        </div>
      </div>
    </div>

    <!-- Filters -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4 mb-6">
      <div class="flex items-center gap-4">
        <div class="flex-1">
          <input
            v-model="searchQuery"
            type="text"
            :placeholder="$t('tools.admin.agentsTool.searchAgents')"
            class="w-full px-4 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary"
          />
        </div>
        <select
          v-model="filterStatus"
          class="px-4 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
        >
          <option value="all">{{ $t('tools.admin.agentsTool.allStatus') }}</option>
          <option value="active">{{ $t('tools.admin.agentsTool.active') }}</option>
          <option value="idle">{{ $t('tools.admin.agentsTool.idle') }}</option>
          <option value="error">{{ $t('tools.admin.agentsTool.error') }}</option>
          <option value="stopped">{{ $t('tools.admin.agentsTool.stopped') }}</option>
        </select>
        <button
          @click="pauseAll"
          :title="$t('tools.admin.agentsTool.globalControls')"
          class="px-3 py-2 text-sm bg-autobot-bg-tertiary text-autobot-text-primary rounded-lg hover:shadow-md"
        >
          {{ $t('tools.admin.agentsTool.pauseAll') }}
        </button>
        <button
          @click="resumeAll"
          :title="$t('tools.admin.agentsTool.globalControls')"
          class="px-3 py-2 text-sm bg-autobot-primary text-autobot-text-on-primary hover:bg-autobot-primary-hover rounded-lg"
        >
          {{ $t('tools.admin.agentsTool.resumeAll') }}
        </button>
        <button
          @click="refreshPoller.start('')"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 flex items-center gap-2"
        >
          <Icon name="refresh" size="sm" :spin="loading" />
          {{ $t('tools.admin.agentsTool.refresh') }}
        </button>
      </div>
    </div>

    <PollingPausedAlert :poller="refreshPoller" :message="t('common.polling.paused')" :retry-label="t('common.polling.retry')" class="mb-6" @retry="refreshPoller.start('')" />

    <!-- Error Message -->
    <BaseAlert v-if="error" variant="error" class="mb-6" :message="error" />

    <!-- Agents Grid -->
    <div v-if="loading && !agents.length" class="text-center py-12">
      <BaseSpinner size="lg" class="text-autobot-primary" />
      <p class="mt-4 text-autobot-text-secondary">{{ $t('tools.admin.agentsTool.loadingAgents') }}</p>
    </div>

    <EmptyState v-else-if="filteredAgents.length === 0">
      <template #icon><Icon name="users" size="2xl" /></template>
      <template #description>
        {{ $t('tools.admin.agentsTool.noAgentsFound') }}
      </template>
    </EmptyState>

    <div v-else class="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div
        v-for="agent in filteredAgents"
        :key="agent.name"
        @click="selectAgent(agent)"
        :class="[
          'bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 cursor-pointer transition-all',
          selectedAgent?.name === agent.name ? 'ring-2 ring-autobot-primary' : 'hover:shadow-md'
        ]"
      >
        <!-- Agent Header -->
        <div class="flex items-start justify-between mb-4">
          <div class="flex items-center gap-3">
            <div class="relative">
              <div class="w-10 h-10 bg-autobot-primary-bg rounded-lg flex items-center justify-center">
                <Icon name="desktop" size="lg" class="text-autobot-primary" />
              </div>
              <div :class="['absolute -bottom-1 -right-1 w-3 h-3 rounded-full border-2 border-white', getStatusDot(agent.status)]"></div>
            </div>
            <div>
              <h3 class="font-semibold text-autobot-text-primary">{{ agent.name }}</h3>
              <p v-if="agent.type" class="text-sm text-autobot-text-tertiary">{{ agent.type }}</p>
            </div>
          </div>
          <span :class="['px-2 py-1 text-xs font-medium rounded-full', getStatusClass(agent.status)]">
            {{ agent.status ?? $t('tools.admin.agentsTool.notReported') }}
          </span>
        </div>

        <!-- Description -->
        <p class="text-sm text-autobot-text-secondary mb-4">{{ agent.description }}</p>

        <!-- Stats -->
        <div class="grid grid-cols-2 gap-4 mb-4">
          <div>
            <p class="text-xs text-autobot-text-tertiary">{{ $t('tools.admin.agentsTool.tasksCompleted') }}</p>
            <p class="text-lg font-bold text-autobot-text-primary">{{ formatStat(agent.tasksCompleted) }}</p>
          </div>
          <div>
            <p class="text-xs text-autobot-text-tertiary">{{ $t('tools.admin.agentsTool.successRate') }}</p>
            <p class="text-lg font-bold text-autobot-text-primary">{{ formatStat(agent.successRate, '%') }}</p>
          </div>
        </div>

        <!-- Capabilities -->
        <div class="mb-4">
          <p class="text-xs text-autobot-text-tertiary mb-2">{{ $t('tools.admin.agentsTool.capabilities') }}</p>
          <div class="flex flex-wrap gap-1">
            <span
              v-for="cap in agent.capabilities"
              :key="cap"
              class="px-2 py-1 text-xs bg-autobot-pill-idle-bg text-autobot-pill-idle-fg rounded-sm"
            >
              {{ cap }}
            </span>
          </div>
        </div>

        <!-- Last Activity: no backend field yet (#22175) -->
        <div class="flex items-center justify-between text-xs text-autobot-text-tertiary pt-4 border-t border-autobot-border">
          <span>{{ $t('tools.admin.agentsTool.noLastActivity') }}</span>
        </div>
      </div>
    </div>
  </div>
</template>
