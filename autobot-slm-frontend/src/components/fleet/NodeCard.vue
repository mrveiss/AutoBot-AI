<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * NodeCard - Fleet node summary card.
 *
 * Issue #754: Added ARIA labels for icon-only buttons, role="listitem",
 * progress bar accessibility, dropdown menu roles, status labels.
 */

import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { SLMNode } from '@/types/slm'
import { useFleetStore } from '@/stores/fleet'
import { BaseAlert, createRecencyFormatter, DEFAULT_SSH_PORT } from '@autobot/ui'

const props = defineProps<{
  node: SLMNode
}>()

const emit = defineEmits<{
  (e: 'action', action: string, nodeId: string): void
}>()

const { t, locale } = useI18n()
const formatHeartbeatAge = createRecencyFormatter({ locale: () => locale.value, style: 'narrow', maxUnit: 'hour' })
const fleetStore = useFleetStore()
const showMenu = ref(false)

const statusClass = computed(() => {
  switch (props.node.status) {
    case 'online': return 'bg-autobot-dot-ok'
    case 'degraded': return 'bg-autobot-dot-warn'
    case 'offline': return 'bg-autobot-dot-idle'
    case 'error': return 'bg-autobot-dot-bad'
    case 'enrolling': return 'bg-autobot-primary animate-pulse'
    case 'pending': return 'bg-autobot-dot-idle'
    case 'decommissioned': return 'bg-autobot-border-strong'
    default: return 'bg-autobot-dot-idle'
  }
})

const statusText = computed(() => {
  return props.node.status.charAt(0).toUpperCase() + props.node.status.slice(1)
})

const lastSeen = computed(() => {
  // Issue #989: online nodes are actively connected — last_heartbeat can be stale
  if (props.node.status === 'online') return t('fleet.nodeCard.justNow')
  if (!props.node.health?.last_heartbeat) return t('fleet.nodeCard.never')
  return formatHeartbeatAge(props.node.health.last_heartbeat)
})

const canEnroll = computed(() => {
  return props.node.status === 'pending'
})

// #12477: A degraded/offline/error node has a broken connection the operator
// must be able to re-establish. The POST /nodes/{id}/enroll endpoint has no
// status guard and re-runs the enrollment flow (reinstalls the key via an
// SSH password), so recovery reuses the same 'enroll' action. This is
// distinct from the decommissioned-only 'reenroll' endpoint, which rejects any
// non-decommissioned node.
const canRecover = computed(() => {
  return (
    props.node.status === 'degraded' ||
    props.node.status === 'offline' ||
    props.node.status === 'error'
  )
})

const isDecommissioned = computed(() => {
  return props.node.status === 'decommissioned'
})

const isEnrolling = computed(() => {
  return props.node.status === 'enrolling'
})

const authMethodBadge = computed(() => {
  const method = props.node.auth_method || 'password'
  switch (method) {
    case 'key':
      return { label: t('fleet.nodeCard.authMethodKey'), class: 'bg-autobot-illus-1-tint text-autobot-text-primary' }
    case 'pki':
      return { label: t('fleet.nodeCard.authMethodPki'), class: 'bg-autobot-illus-2-tint text-autobot-text-primary' }
    default:
      return { label: t('fleet.nodeCard.authMethodPassword'), class: 'bg-autobot-illus-3-tint text-autobot-text-primary' }
  }
})

function handleAction(action: string): void {
  showMenu.value = false
  emit('action', action, props.node.node_id)
}

function toggleMenu(): void {
  showMenu.value = !showMenu.value
}

function closeMenu(): void {
  showMenu.value = false
}

/**
 * Handle keyboard events for dropdown menu items.
 *
 * Helper for NodeCard keyboard navigation (Issue #754).
 */
function handleMenuKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    showMenu.value = false
  }
}

// A2A skill count badge (Issue #962)
const a2aSkillCount = computed(() => props.node.a2a_card?.skills?.length ?? null)

// Update indicators (#682)
const updateSummary = computed(() => {
  return fleetStore.getNodeUpdateSummary(props.node.node_id)
})

const hasUpdates = computed(() => {
  return (updateSummary.value?.total_updates ?? 0) > 0
})

// Issue #1019: Per-service health counts from backend
const serviceSummary = computed(() => props.node.service_summary ?? null)
const hasFailedServices = computed(() => (serviceSummary.value?.failed ?? 0) > 0)
</script>

<template>
  <div
    :class="['card p-4 hover:shadow-md transition-shadow relative', isDecommissioned ? 'opacity-60 border-dashed' : '']"
    role="listitem"
    :aria-label="$t('fleet.nodeCard.nodeStatusAria', { hostname: node.hostname, status: statusText })"
    @mouseleave="closeMenu"
  >
    <!-- Header -->
    <div class="flex items-start justify-between mb-3">
      <div class="flex items-center gap-2 min-w-0 flex-1">
        <div
          :class="['w-3 h-3 rounded-full shrink-0', statusClass]"
          role="img"
          :aria-label="$t('fleet.nodeCard.statusAria', { status: statusText })"
        ></div>
        <span class="font-medium text-autobot-text-primary truncate">{{ node.hostname }}</span>
      </div>
      <div class="flex items-center gap-2">
        <span class="text-xs text-autobot-text-tertiary whitespace-nowrap">{{ statusText }}</span>
        <!-- Actions Menu Button -->
        <div class="relative">
          <button
            @click.stop="toggleMenu"
            class="p-1 text-autobot-text-tertiary hover:text-autobot-text-secondary transition-colors rounded-sm hover:bg-autobot-bg-hover"
            :aria-label="$t('fleet.nodeCard.actionsForNodeAria', { hostname: node.hostname })"
            :aria-expanded="showMenu"
            aria-haspopup="true"
          >
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 5v.01M12 12v.01M12 19v.01M12 6a1 1 0 110-2 1 1 0 010 2zm0 7a1 1 0 110-2 1 1 0 010 2zm0 7a1 1 0 110-2 1 1 0 010 2z" />
            </svg>
          </button>
          <!-- Dropdown Menu -->
          <div
            v-if="showMenu"
            class="absolute right-0 top-full mt-1 w-48 bg-autobot-bg-elevated rounded-lg shadow-lg border border-autobot-border py-1 z-(--z-50)"
            role="menu"
            :aria-label="$t('fleet.nodeCard.actionsForNodeAria', { hostname: node.hostname })"
            @keydown="handleMenuKeydown"
          >
            <button @click="handleAction('edit')" role="menuitem" class="w-full px-4 py-2 text-left text-sm text-autobot-text-secondary hover:bg-autobot-bg-hover flex items-center gap-2">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
              </svg>
              {{ $t('fleet.nodeCard.editNode') }}
            </button>
            <button @click="handleAction('roles')" role="menuitem" class="w-full px-4 py-2 text-left text-sm text-autobot-text-secondary hover:bg-autobot-bg-hover flex items-center gap-2">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 7h.01M7 3h5c.512 0 1.024.195 1.414.586l7 7a2 2 0 010 2.828l-7 7a2 2 0 01-2.828 0l-7-7A1.994 1.994 0 013 12V7a4 4 0 014-4z" />
              </svg>
              {{ $t('fleet.nodeCard.manageRoles') }}
            </button>
            <button v-if="canEnroll || canRecover" @click="handleAction('enroll')" :disabled="isEnrolling" role="menuitem" data-test="enroll-action" :class="['w-full px-4 py-2 text-left text-sm flex items-center gap-2 disabled:opacity-50', canRecover ? 'text-autobot-success hover:bg-autobot-success-bg' : 'text-autobot-text-secondary hover:bg-autobot-bg-hover']">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              {{ isEnrolling ? $t('fleet.nodeCard.enrolling') : canRecover ? $t('fleet.nodeCard.recoverConnection') : $t('fleet.nodeCard.enrollNode') }}
            </button>
            <button @click="handleAction('test')" role="menuitem" class="w-full px-4 py-2 text-left text-sm text-autobot-text-secondary hover:bg-autobot-bg-hover flex items-center gap-2">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8.111 16.404a5.5 5.5 0 017.778 0M12 20h.01m-7.08-7.071c3.904-3.905 10.236-3.905 14.141 0M1.394 9.393c5.857-5.857 15.355-5.857 21.213 0" />
              </svg>
              {{ $t('fleet.nodeCard.testConnection') }}
            </button>
            <button @click="handleAction('certificate')" role="menuitem" class="w-full px-4 py-2 text-left text-sm text-autobot-text-secondary hover:bg-autobot-bg-hover flex items-center gap-2">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z" />
              </svg>
              {{ $t('fleet.nodeCard.certificate') }}
            </button>
            <button @click="handleAction('events')" role="menuitem" class="w-full px-4 py-2 text-left text-sm text-autobot-text-secondary hover:bg-autobot-bg-hover flex items-center gap-2">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              {{ $t('fleet.nodeCard.viewEvents') }}
            </button>
            <button @click="handleAction('services')" role="menuitem" class="w-full px-4 py-2 text-left text-sm text-autobot-text-secondary hover:bg-autobot-bg-hover flex items-center gap-2">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 12h14M5 12a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v4a2 2 0 01-2 2M5 12a2 2 0 00-2 2v4a2 2 0 002 2h14a2 2 0 002-2v-4a2 2 0 00-2-2m-2-4h.01M17 16h.01" />
              </svg>
              {{ $t('fleet.nodeCard.services') }}
            </button>
            <!-- Re-enroll for decommissioned nodes (#2681) -->
            <button
              v-if="isDecommissioned"
              @click="handleAction('reenroll')"
              role="menuitem"
              class="w-full px-4 py-2 text-left text-sm text-autobot-success hover:bg-autobot-success-bg flex items-center gap-2"
            >
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
              </svg>
              {{ $t('fleet.nodeCard.reEnrollNode') }}
            </button>
            <hr class="my-1 border-autobot-border" role="separator" />
            <button
              v-if="!isDecommissioned && !node.node_id.startsWith('00-')"
              @click="handleAction('decommission')"
              role="menuitem"
              class="w-full px-4 py-2 text-left text-sm text-autobot-error hover:bg-autobot-error-bg flex items-center gap-2"
            >
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M18.364 18.364A9 9 0 005.636 5.636m12.728 12.728A9 9 0 015.636 5.636m12.728 12.728L5.636 5.636" />
              </svg>
              {{ $t('fleet.nodeCard.decommission') }}
            </button>
            <button @click="handleAction('delete')" role="menuitem" class="w-full px-4 py-2 text-left text-sm text-autobot-error hover:bg-autobot-error-bg flex items-center gap-2">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
              </svg>
              {{ $t('fleet.nodeCard.deleteNode') }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- IP Address & Auth Method -->
    <div class="flex items-center justify-between mb-3">
      <div class="text-sm text-autobot-text-tertiary">
        {{ node.ip_address }}
        <span v-if="node.ssh_port && node.ssh_port !== DEFAULT_SSH_PORT" class="text-autobot-text-tertiary">:{{ node.ssh_port }}</span>
      </div>
      <span
        :class="['px-2 py-0.5 text-xs font-medium rounded-sm', authMethodBadge.class]"
        :title="$t('fleet.nodeCard.authenticationAria', { method: authMethodBadge.label })"
      >
        {{ authMethodBadge.label }}
      </span>
    </div>

    <!-- Enrolling Transition Indicator -->
    <BaseAlert
      v-if="isEnrolling"
      variant="info"
      size="compact"
      class="mb-3"
      :message="$t('fleet.nodeCard.transitioningToSSHKey')"
      :aria-label="$t('fleet.nodeCard.nodeIsBeingEnrolledAria')"
    >
      <template #icon>
        <svg class="w-4 h-4 animate-spin" fill="none" viewBox="0 0 24 24" aria-hidden="true">
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
        </svg>
      </template>
    </BaseAlert>

    <!-- Roles -->
    <div class="flex flex-wrap gap-1 mb-3" :aria-label="$t('fleet.nodeCard.assignedRolesAria')">
      <span
        v-for="role in node.roles"
        :key="role"
        class="px-2 py-0.5 text-xs font-medium bg-autobot-primary-bg text-autobot-primary-hover rounded-sm"
      >
        {{ role }}
      </span>
      <span v-if="node.roles.length === 0" class="text-xs text-autobot-text-tertiary italic">
        {{ $t('fleet.nodeCard.noRolesAssigned') }}
      </span>
    </div>

    <!-- A2A Agent Card badge (Issue #962) -->
    <div v-if="a2aSkillCount !== null" class="flex items-center gap-1.5 mb-2">
      <span
        class="inline-flex items-center gap-1 px-2 py-0.5 text-xs font-medium rounded-sm bg-autobot-illus-1-tint text-autobot-text-primary border border-autobot-border-strong"
        :title="$t('fleet.nodeCard.a2aAgentCardAria', { count: a2aSkillCount, plural: a2aSkillCount !== 1 ? 's' : '' })"
      >
        <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
        </svg>
        {{ $t('fleet.nodeCard.a2aAgentCardBadge', { count: a2aSkillCount, plural: a2aSkillCount !== 1 ? 's' : '' }) }}
      </span>
    </div>

    <!-- Update Status Badge (#682) -->
    <div v-if="hasUpdates" class="flex items-center gap-2 mb-3">
      <button
        @click="handleAction('updates')"
        :aria-label="$t('fleet.nodeCard.updatesAvailableForNodeAria', { count: updateSummary?.total_updates, hostname: node.hostname })"
        class="flex items-center gap-1.5 px-2 py-1 text-xs font-medium rounded-md bg-autobot-warning-bg border border-autobot-warning-light text-autobot-pill-warn-fg hover:bg-autobot-pill-warn-bg transition-colors w-full"
      >
        <svg class="w-3.5 h-3.5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
        </svg>
        <span v-if="updateSummary?.system_updates" class="whitespace-nowrap">
          {{ $t('fleet.nodeCard.packagesCount', { count: updateSummary.system_updates, plural: updateSummary.system_updates !== 1 ? 's' : '' }) }}
        </span>
        <span v-if="updateSummary?.system_updates && updateSummary?.code_update_available" class="text-autobot-warning" aria-hidden="true">+</span>
        <span v-if="updateSummary?.code_update_available" class="whitespace-nowrap">{{ $t('fleet.nodeCard.codeUpdateLabel') }}</span>
      </button>
    </div>

    <!-- Health Metrics (Issue #754: progressbar roles) -->
    <div v-if="node.health" class="space-y-2 mb-3" :aria-label="$t('fleet.nodeCard.healthMetricsAria')">
      <!-- CPU -->
      <div class="flex items-center gap-2 text-xs">
        <span class="w-12 text-autobot-text-tertiary" :id="`cpu-label-${node.node_id}`">{{ $t('fleet.nodeCard.cpu') }}</span>
        <div class="flex-1 h-2 bg-autobot-bg-active rounded-full overflow-hidden" role="progressbar" :aria-valuenow="node.health.cpu_percent" aria-valuemin="0" aria-valuemax="100" :aria-labelledby="`cpu-label-${node.node_id}`">
          <div
            :class="['h-full rounded-full transition-all', node.health.cpu_percent > 80 ? 'bg-autobot-dot-bad' : node.health.cpu_percent > 60 ? 'bg-autobot-dot-warn' : 'bg-autobot-dot-ok']"
            :style="{ width: `${node.health.cpu_percent}%` }"
          ></div>
        </div>
        <span class="w-8 text-right text-autobot-text-secondary">{{ node.health.cpu_percent?.toFixed(0) || 0 }}%</span>
      </div>

      <!-- Memory -->
      <div class="flex items-center gap-2 text-xs">
        <span class="w-12 text-autobot-text-tertiary" :id="`mem-label-${node.node_id}`">{{ $t('fleet.nodeCard.memory') }}</span>
        <div class="flex-1 h-2 bg-autobot-bg-active rounded-full overflow-hidden" role="progressbar" :aria-valuenow="node.health.memory_percent" aria-valuemin="0" aria-valuemax="100" :aria-labelledby="`mem-label-${node.node_id}`">
          <div
            :class="['h-full rounded-full transition-all', node.health.memory_percent > 80 ? 'bg-autobot-dot-bad' : node.health.memory_percent > 60 ? 'bg-autobot-dot-warn' : 'bg-autobot-dot-ok']"
            :style="{ width: `${node.health.memory_percent}%` }"
          ></div>
        </div>
        <span class="w-8 text-right text-autobot-text-secondary">{{ node.health.memory_percent?.toFixed(0) || 0 }}%</span>
      </div>

      <!-- Disk -->
      <div class="flex items-center gap-2 text-xs">
        <span class="w-12 text-autobot-text-tertiary" :id="`disk-label-${node.node_id}`">{{ $t('fleet.nodeCard.disk') }}</span>
        <div class="flex-1 h-2 bg-autobot-bg-active rounded-full overflow-hidden" role="progressbar" :aria-valuenow="node.health.disk_percent" aria-valuemin="0" aria-valuemax="100" :aria-labelledby="`disk-label-${node.node_id}`">
          <div
            :class="['h-full rounded-full transition-all', node.health.disk_percent > 80 ? 'bg-autobot-dot-bad' : node.health.disk_percent > 60 ? 'bg-autobot-dot-warn' : 'bg-autobot-dot-ok']"
            :style="{ width: `${node.health.disk_percent}%` }"
          ></div>
        </div>
        <span class="w-8 text-right text-autobot-text-secondary">{{ node.health.disk_percent?.toFixed(0) || 0 }}%</span>
      </div>
    </div>

    <!-- No Health Data -->
    <div v-else class="text-xs text-autobot-text-tertiary italic mb-3 py-4 text-center">
      {{ $t('fleet.nodeCard.noHealthDataAvailable') }}
    </div>

    <!-- Service Health Summary (Issue #1019) -->
    <div
      v-if="serviceSummary && serviceSummary.total > 0"
      class="flex items-center gap-2 mb-3 text-xs"
      :aria-label="$t('fleet.nodeCard.serviceHealthSummaryAria')"
    >
      <span class="text-autobot-text-tertiary">{{ $t('fleet.nodeCard.services1') }}</span>
      <span v-if="serviceSummary.running > 0" class="inline-flex items-center gap-1 text-autobot-success">
        <span class="w-1.5 h-1.5 rounded-full bg-autobot-dot-ok"></span>{{ serviceSummary.running }}
      </span>
      <span v-if="serviceSummary.stopped > 0" class="inline-flex items-center gap-1 text-autobot-text-tertiary">
        <span class="w-1.5 h-1.5 rounded-full bg-autobot-dot-idle"></span>{{ serviceSummary.stopped }}
      </span>
      <span v-if="hasFailedServices" class="inline-flex items-center gap-1 text-autobot-error font-medium">
        <span class="w-1.5 h-1.5 rounded-full bg-autobot-dot-bad"></span>{{ serviceSummary.failed }}
      </span>
    </div>

    <!-- Footer -->
    <div class="flex items-center justify-between pt-3 border-t border-autobot-border-subtle">
      <span class="text-xs text-autobot-text-tertiary">{{ $t('fleet.nodeCard.lastSeen', { time: lastSeen }) }}</span>
      <div class="flex gap-1">
        <button
          @click="handleAction('view')"
          class="p-1.5 text-autobot-text-tertiary hover:text-autobot-primary hover:bg-autobot-primary-bg transition-colors rounded-sm"
          :aria-label="$t('fleet.nodeCard.viewDetailsForNodeAria', { hostname: node.hostname })"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
          </svg>
        </button>
        <button
          @click="handleAction('restart')"
          class="p-1.5 text-autobot-text-tertiary hover:text-autobot-warning hover:bg-autobot-warning-bg transition-colors rounded-sm"
          :aria-label="$t('fleet.nodeCard.restartNodeAria', { hostname: node.hostname })"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
        </button>
      </div>
    </div>
  </div>
</template>
