<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * AlertRulesView - Performance alert rule management
 *
 * Displays alert rules in a table with create, edit, toggle, and delete actions.
 * Issue #752 - Comprehensive performance monitoring.
 */

import { ref, onMounted } from 'vue'
import { usePerformanceMonitoring } from '@/composables/usePerformanceMonitoring'
import { formatFleetDateTime } from '@/composables/useTimezone'
import type { AlertRule } from '@/composables/usePerformanceMonitoring'
import { BaseAlert, BaseModal } from '@autobot/ui'

const {
  alertRules,
  loading,
  error,
  fetchAlertRules,
  createAlertRule,
  updateAlertRule,
  deleteAlertRule,
} = usePerformanceMonitoring()

// Modal state
const showCreateModal = ref(false)
const showEditModal = ref(false)
const showDeleteConfirm = ref(false)
const editTarget = ref<AlertRule | null>(null)
const deleteTarget = ref<AlertRule | null>(null)

// Form state
const form = ref(getDefaultForm())

const metricTypeOptions = [
  { label: 'Latency', value: 'latency' },
  { label: 'Error Rate', value: 'error_rate' },
  { label: 'Throughput', value: 'throughput' },
  { label: 'CPU Usage', value: 'cpu_usage' },
  { label: 'Memory Usage', value: 'memory_usage' },
  { label: 'Disk Usage', value: 'disk_usage' },
]

const conditionOptions = [
  { label: 'Greater Than', value: 'gt' },
  { label: 'Greater or Equal', value: 'gte' },
  { label: 'Less Than', value: 'lt' },
  { label: 'Less or Equal', value: 'lte' },
  { label: 'Equals', value: 'eq' },
]

const severityOptions = [
  { label: 'Info', value: 'info' },
  { label: 'Warning', value: 'warning' },
  { label: 'Critical', value: 'critical' },
]

onMounted(() => {
  fetchAlertRules()
})

/**
 * Get default form values.
 */
function getDefaultForm() {
  return {
    name: '',
    description: '',
    metric_type: 'latency',
    condition: 'gt',
    threshold: 1000,
    duration_seconds: 60,
    severity: 'warning',
    node_id: '',
    enabled: true,
  }
}

/**
 * Reset form to defaults.
 */
function resetForm(): void {
  form.value = getDefaultForm()
}

/**
 * Get severity badge classes.
 */
function severityBadgeClass(severity: string): string {
  switch (severity) {
    case 'info': return 'bg-autobot-pill-info-bg text-autobot-pill-info-fg'
    case 'warning': return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    case 'critical': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    default: return 'bg-autobot-bg-tertiary text-autobot-text-secondary'
  }
}

/**
 * Format condition for display.
 */
function formatCondition(condition: string): string {
  switch (condition) {
    case 'gt': return '>'
    case 'gte': return '>='
    case 'lt': return '<'
    case 'lte': return '<='
    case 'eq': return '='
    default: return condition
  }
}

function formatLastTriggered(dateStr: string | null): string {
  return formatFleetDateTime(dateStr)
}

/**
 * Open create modal.
 */
function openCreateModal(): void {
  resetForm()
  showCreateModal.value = true
}

/**
 * Open edit modal for a rule.
 */
function openEditModal(rule: AlertRule): void {
  editTarget.value = rule
  form.value = {
    name: rule.name,
    description: rule.description ?? '',
    metric_type: rule.metric_type,
    condition: rule.condition,
    threshold: rule.threshold,
    duration_seconds: rule.duration_seconds,
    severity: rule.severity,
    node_id: rule.node_id ?? '',
    enabled: rule.enabled,
  }
  showEditModal.value = true
}

/**
 * Handle create form submission.
 */
async function handleCreate(): Promise<void> {
  const rule = {
    name: form.value.name,
    description: form.value.description || null,
    metric_type: form.value.metric_type,
    condition: form.value.condition,
    threshold: form.value.threshold,
    duration_seconds: form.value.duration_seconds,
    severity: form.value.severity,
    node_id: form.value.node_id || null,
    enabled: form.value.enabled,
  }
  const result = await createAlertRule(rule)
  if (result) {
    showCreateModal.value = false
    resetForm()
  }
}

/**
 * Handle edit form submission.
 */
async function handleEdit(): Promise<void> {
  if (!editTarget.value) return
  const updates = {
    name: form.value.name,
    description: form.value.description || null,
    metric_type: form.value.metric_type,
    condition: form.value.condition,
    threshold: form.value.threshold,
    duration_seconds: form.value.duration_seconds,
    severity: form.value.severity,
    node_id: form.value.node_id || null,
    enabled: form.value.enabled,
  }
  const result = await updateAlertRule(editTarget.value.rule_id, updates)
  if (result) {
    showEditModal.value = false
    editTarget.value = null
    resetForm()
  }
}

/**
 * Toggle rule enabled state.
 */
async function toggleEnabled(rule: AlertRule): Promise<void> {
  await updateAlertRule(rule.rule_id, { enabled: !rule.enabled })
}

/**
 * Prompt for rule deletion confirmation.
 */
function confirmDelete(rule: AlertRule): void {
  deleteTarget.value = rule
  showDeleteConfirm.value = true
}

/**
 * Execute rule deletion.
 */
async function handleDelete(): Promise<void> {
  if (!deleteTarget.value) return
  await deleteAlertRule(deleteTarget.value.rule_id)
  showDeleteConfirm.value = false
  deleteTarget.value = null
}
</script>

<template>
  <div class="p-6">
    <!-- Error Banner -->
    <BaseAlert v-if="error" variant="error" class="mb-4" :message="error" />

    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div>
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('performance.alertRulesView.alertRules') }}</h2>
        <p class="text-sm text-autobot-text-tertiary">{{ $t('performance.alertRulesView.countRulePluralConfigured', { count: alertRules.length, plural: alertRules.length !== 1 ? 's' : '' }) }}</p>
      </div>
      <button
        @click="openCreateModal"
        class="flex items-center gap-2 px-4 py-2 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-lg hover:bg-autobot-primary-hover transition-colors"
      >
        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
        </svg>
        {{ $t('performance.alertRulesView.createRule') }}
      </button>
    </div>

    <!-- Rules Table -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border">
      <div v-if="alertRules.length === 0 && !loading" class="p-8 text-center text-autobot-text-tertiary">
        {{ $t('performance.alertRulesView.noAlertRulesConfigured') }}
      </div>
      <div v-else class="overflow-x-auto">
        <table class="min-w-full divide-y divide-autobot-border">
          <thead class="bg-autobot-bg-secondary">
            <tr>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('performance.alertRulesView.name') }}</th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('performance.alertRulesView.metric') }}</th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('performance.alertRulesView.condition') }}</th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('performance.alertRulesView.severity') }}</th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('performance.alertRulesView.enabled') }}</th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('performance.alertRulesView.lastTriggered') }}</th>
              <th class="px-4 py-2 text-right text-xs font-medium text-autobot-text-tertiary uppercase">{{ $t('performance.alertRulesView.actions') }}</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-autobot-border">
            <tr v-for="rule in alertRules" :key="rule.rule_id" class="hover:bg-autobot-bg-hover">
              <td class="px-4 py-3">
                <div class="text-sm font-medium text-autobot-text-primary">{{ rule.name }}</div>
                <div v-if="rule.description" class="text-xs text-autobot-text-tertiary">
                  {{ rule.description }}
                </div>
              </td>
              <td class="px-4 py-3 text-sm text-autobot-text-secondary capitalize">
                {{ rule.metric_type.replaceAll('_', ' ') }}
              </td>
              <td class="px-4 py-3 text-sm font-mono text-autobot-text-secondary">
                {{ formatCondition(rule.condition) }} {{ rule.threshold }}
                <span class="text-autobot-text-tertiary text-xs">
                  ({{ rule.duration_seconds }}s)
                </span>
              </td>
              <td class="px-4 py-3">
                <span
                  :class="[
                    'px-2 py-0.5 text-xs font-medium rounded-full capitalize',
                    severityBadgeClass(rule.severity)
                  ]"
                >
                  {{ rule.severity }}
                </span>
              </td>
              <td class="px-4 py-3">
                <button
                  @click="toggleEnabled(rule)"
                  :class="[
                    'relative inline-flex h-5 w-9 items-center rounded-full transition-colors',
                    rule.enabled ? 'bg-autobot-dot-ok' : 'bg-autobot-border-strong'
                  ]"
                  :title="rule.enabled ? 'Disable' : 'Enable'"
                >
                  <span
                    :class="[
                      'inline-block h-3.5 w-3.5 rounded-full bg-autobot-bg-secondary transition-transform',
                      rule.enabled ? 'translate-x-4.5' : 'translate-x-0.5'
                    ]"
                  ></span>
                </button>
              </td>
              <td class="px-4 py-3 text-sm text-autobot-text-tertiary whitespace-nowrap">
                {{ formatLastTriggered(rule.last_triggered) }}
              </td>
              <td class="px-4 py-3 text-right">
                <div class="flex items-center justify-end gap-2">
                  <button
                    @click="openEditModal(rule)"
                    class="text-xs text-autobot-primary hover:text-autobot-primary-dark transition-colors"
                  >
                    {{ $t('performance.alertRulesView.edit') }}
                  </button>
                  <button
                    @click="confirmDelete(rule)"
                    class="text-xs text-autobot-error hover:bg-autobot-pill-bad-bg hover:text-autobot-pill-bad-fg transition-colors"
                  >
                    {{ $t('performance.alertRulesView.delete') }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Create/Edit Rule Modal -->
    <BaseModal
      :model-value="showCreateModal || showEditModal"
      :title="showEditModal ? $t('performance.alertRulesView.editAlertRule') : $t('performance.alertRulesView.createAlertRule')"
      width="32rem"
      :close-label="$t('ui.modal.closeDialog')"
      @close="showCreateModal = false; showEditModal = false"
    >
      <form
        id="alert-rule-form"
        @submit.prevent="showEditModal ? handleEdit() : handleCreate()"
        class="space-y-4"
      >
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.name') }}</label>
          <input
            v-model="form.name"
            type="text"
            required
            class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            :placeholder="$t('performance.alertRulesView.highLatencyAlert')"
          />
        </div>
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.description') }}</label>
          <input
            v-model="form.description"
            type="text"
            class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            :placeholder="$t('performance.alertRulesView.optionalDescription')"
          />
        </div>
        <div class="grid grid-cols-2 gap-4">
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.metricType') }}</label>
            <select
              v-model="form.metric_type"
              class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            >
              <option v-for="opt in metricTypeOptions" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.condition') }}</label>
            <select
              v-model="form.condition"
              class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            >
              <option v-for="opt in conditionOptions" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </div>
        </div>
        <div class="grid grid-cols-3 gap-4">
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.threshold') }}</label>
            <input
              v-model.number="form.threshold"
              type="number"
              step="any"
              required
              class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.durationS') }}</label>
            <input
              v-model.number="form.duration_seconds"
              type="number"
              min="1"
              required
              class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.severity') }}</label>
            <select
              v-model="form.severity"
              class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            >
              <option v-for="opt in severityOptions" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </div>
        </div>
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('performance.alertRulesView.nodeIDOptional') }}</label>
          <input
            v-model="form.node_id"
            type="text"
            class="w-full border border-autobot-border-strong rounded-lg px-3 py-2 text-sm"
            :placeholder="$t('performance.alertRulesView.leaveEmptyForAllNodes')"
          />
        </div>
        <div class="flex items-center gap-2">
          <input
            v-model="form.enabled"
            type="checkbox"
            id="rule-enabled"
            class="rounded-sm border-autobot-border-strong"
          />
          <label for="rule-enabled" class="text-sm text-autobot-text-secondary">{{ $t('performance.alertRulesView.enabled') }}</label>
        </div>
      </form>
      <template #actions>
        <div class="flex justify-end gap-3">
          <button
            type="button"
            @click="showCreateModal = false; showEditModal = false"
            class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover"
          >
            {{ $t('performance.alertRulesView.cancel') }}
          </button>
          <button
            type="submit"
            form="alert-rule-form"
            :disabled="!form.name || loading"
            class="px-4 py-2 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
          >
            {{ showEditModal ? $t('performance.alertRulesView.save') : $t('performance.alertRulesView.create') }}
          </button>
        </div>
      </template>
    </BaseModal>

    <!-- Delete Confirmation Modal -->
    <BaseModal
      v-model="showDeleteConfirm"
      :title="$t('performance.alertRulesView.deleteAlertRule')"
      size="sm"
      :close-label="$t('ui.modal.closeDialog')"
    >
      <p class="text-sm text-autobot-text-secondary">
        {{ $t('performance.alertRulesView.areYouSureYou') }}
        <span class="font-medium">"{{ deleteTarget?.name }}"</span>{{ $t('performance.alertRulesView.thisActionCannotBe') }}
      </p>
      <template #actions>
        <button
          @click="showDeleteConfirm = false"
          class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover"
        >
          {{ $t('performance.alertRulesView.cancel') }}
        </button>
        <button
          @click="handleDelete"
          :disabled="loading"
          class="px-4 py-2 text-sm font-medium text-(--text-on-error) bg-autobot-error-solid rounded-lg hover:bg-(--color-error-solid-hover) disabled:opacity-50"
        >
          {{ $t('performance.alertRulesView.delete') }}
        </button>
      </template>
    </BaseModal>
  </div>
</template>
