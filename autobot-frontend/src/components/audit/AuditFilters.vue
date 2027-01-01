<template>
  <div class="audit-filters">
    <div class="filter-row">
      <!-- Date Range Filter -->
      <div class="filter-group">
        <label for="date-range">{{ $t('audit.filters.dateRange') }}</label>
        <select
          id="date-range"
          :value="filter.dateRange"
          @change="handleDateRangeChange"
        >
          <option value="today">{{ $t('audit.filters.today') }}</option>
          <option value="week">{{ $t('audit.filters.last7Days') }}</option>
          <option value="month">{{ $t('audit.filters.last30Days') }}</option>
          <option value="custom">{{ $t('audit.filters.custom') }}</option>
        </select>
      </div>

      <!-- Custom Date Inputs -->
      <template v-if="filter.dateRange === 'custom'">
        <div class="filter-group">
          <label for="start-date">{{ $t('audit.filters.startDate') }}</label>
          <input
            id="start-date"
            type="datetime-local"
            :value="filter.startDate"
            @input="handleStartDateChange"
          />
        </div>
        <div class="filter-group">
          <label for="end-date">{{ $t('audit.filters.endDate') }}</label>
          <input
            id="end-date"
            type="datetime-local"
            :value="filter.endDate"
            @input="handleEndDateChange"
          />
        </div>
      </template>

      <!-- Operation Filter -->
      <div class="filter-group">
        <label for="operation">{{ $t('audit.filters.operation') }}</label>
        <select
          id="operation"
          :value="filter.operation || ''"
          @change="handleOperationChange"
        >
          <option value="">{{ $t('audit.filters.allOperations') }}</option>
          <optgroup
            v-for="(ops, category) in operationCategories"
            :key="category"
            :label="category"
          >
            <option v-for="op in ops" :key="op" :value="op">
              {{ formatOperationName(op) }}
            </option>
          </optgroup>
        </select>
      </div>

      <!-- Result Filter -->
      <div class="filter-group">
        <label for="result">{{ $t('audit.filters.result') }}</label>
        <select
          id="result"
          :value="filter.result || ''"
          @change="handleResultChange"
        >
          <option value="">{{ $t('audit.filters.allResults') }}</option>
          <option value="success">{{ $t('audit.filters.success') }}</option>
          <option value="denied">{{ $t('audit.filters.denied') }}</option>
          <option value="failed">{{ $t('audit.filters.failed') }}</option>
          <option value="error">{{ $t('audit.filters.error') }}</option>
          <option value="attempted">{{ $t('audit.filters.attempted') }}</option>
        </select>
      </div>
    </div>

    <div class="filter-row">
      <!-- User Filter -->
      <div class="filter-group">
        <label for="user-id">{{ $t('audit.filters.user') }}</label>
        <input
          id="user-id"
          type="text"
          :value="drafts.userId"
          :placeholder="$t('audit.filters.userPlaceholder')"
          @input="handleUserIdChange"
        />
      </div>

      <!-- Session Filter -->
      <div class="filter-group">
        <label for="session-id">{{ $t('audit.filters.session') }}</label>
        <input
          id="session-id"
          type="text"
          :value="drafts.sessionId"
          :placeholder="$t('audit.filters.sessionPlaceholder')"
          @input="handleSessionIdChange"
        />
      </div>

      <!-- VM Filter -->
      <div class="filter-group">
        <label for="vm-name">{{ $t('audit.filters.vm') }}</label>
        <input
          id="vm-name"
          type="text"
          :value="drafts.vmName"
          :placeholder="$t('audit.filters.vmPlaceholder')"
          @input="handleVmNameChange"
        />
      </div>

      <!-- Limit -->
      <div class="filter-group filter-group-small">
        <label for="limit">{{ $t('audit.filters.limit') }}</label>
        <select
          id="limit"
          :value="filter.limit"
          @change="handleLimitChange"
        >
          <option :value="50">50</option>
          <option :value="100">100</option>
          <option :value="250">250</option>
          <option :value="500">500</option>
          <option :value="1000">1000</option>
        </select>
      </div>
    </div>

    <div class="filter-actions">
      <BaseButton @click="applyFilters">
        <Icon name="search" />
        {{ $t('audit.filters.applyFilters') }}
      </BaseButton>
      <BaseButton variant="secondary" @click="resetFilters">
        <Icon name="undo" />
        {{ $t('audit.filters.reset') }}
      </BaseButton>
      <BaseButton variant="ghost"
        v-if="hasActiveFilters"
        @click="clearFilters"
      >
        <Icon name="times" />
        {{ $t('audit.filters.clearAll') }}
      </BaseButton>
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { computed, reactive, watch } from 'vue'
import { useDebouncedFn } from '@/composables/useDebounce'
import type { AuditFilter, AuditResult } from '@/types/audit'

interface Props {
  filter: AuditFilter
  operationCategories: Record<string, string[]>
}

interface Emits {
  (e: 'update:filter', filter: Partial<AuditFilter>): void
  (e: 'apply'): void
  (e: 'reset'): void
}

const props = defineProps<Props>()
const emit = defineEmits<Emits>()

const hasActiveFilters = computed(() => {
  return (
    props.filter.operation !== null ||
    props.filter.result !== null ||
    props.filter.userId !== null ||
    props.filter.sessionId !== null ||
    props.filter.vmName !== null ||
    props.filter.dateRange === 'custom'
  )
})

function formatOperationName(operation: string): string {
  return operation
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

function handleDateRangeChange(event: Event) {
  const target = event.target as HTMLSelectElement
  emit('update:filter', {
    dateRange: target.value as AuditFilter['dateRange']
  })
}

function handleStartDateChange(event: Event) {
  const target = event.target as HTMLInputElement
  emit('update:filter', { startDate: target.value || null })
}

function handleEndDateChange(event: Event) {
  const target = event.target as HTMLInputElement
  emit('update:filter', { endDate: target.value || null })
}

function handleOperationChange(event: Event) {
  const target = event.target as HTMLSelectElement
  emit('update:filter', { operation: target.value || null })
}

function handleResultChange(event: Event) {
  const target = event.target as HTMLSelectElement
  emit('update:filter', {
    result: (target.value as AuditResult) || null
  })
}

// A text field reloads the list and the figures once typing pauses. One timer each, so one field never drops
// another's text; a reset cancels them, or a waiting one would put its text back.
type TextField = 'userId' | 'sessionId' | 'vmName'
// What each text box shows. It follows its own filter value only, so a reload set off by one field cannot put the
// old value back over text another field has not sent yet.
const drafts = reactive<Record<TextField, string>>({ userId: '', sessionId: '', vmName: '' })
for (const field of ['userId', 'sessionId', 'vmName'] as const) {
  watch(() => props.filter[field], (value) => (drafts[field] = value || ''), { immediate: true })
}

const typed = (field: TextField) =>
  useDebouncedFn((value: string) => emit('update:filter', { [field]: value || null }))
const userIdTyped = typed('userId')
const sessionIdTyped = typed('sessionId')
const vmNameTyped = typed('vmName')

function cancelTyped() {
  userIdTyped.cancel()
  sessionIdTyped.cancel()
  vmNameTyped.cancel()
  Object.assign(drafts, { userId: '', sessionId: '', vmName: '' })
}

function handleUserIdChange(event: Event) {
  const target = event.target as HTMLInputElement
  drafts.userId = target.value
  userIdTyped.debouncedFn(target.value)
}

function handleSessionIdChange(event: Event) {
  const target = event.target as HTMLInputElement
  drafts.sessionId = target.value
  sessionIdTyped.debouncedFn(target.value)
}

function handleVmNameChange(event: Event) {
  const target = event.target as HTMLInputElement
  drafts.vmName = target.value
  vmNameTyped.debouncedFn(target.value)
}

function handleLimitChange(event: Event) {
  const target = event.target as HTMLSelectElement
  emit('update:filter', { limit: parseInt(target.value) })
}

function applyFilters() {
  emit('apply')
}

function resetFilters() {
  cancelTyped()
  emit('reset')
}

function clearFilters() {
  cancelTyped()
  emit('update:filter', {
    operation: null,
    result: null,
    userId: null,
    sessionId: null,
    vmName: null,
    dateRange: 'today',
    startDate: null,
    endDate: null
  })
  emit('apply')
}
</script>

<style scoped>
.audit-filters {
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  padding: var(--spacing-4);
  margin-bottom: var(--spacing-4);
}

.filter-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-4);
  margin-bottom: var(--spacing-4);
}

.filter-row:last-of-type {
  margin-bottom: var(--spacing-4);
}

.filter-group {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
  min-width: 150px;
  flex: 1;
}

.filter-group-small {
  flex: 0 0 100px;
  min-width: 80px;
}

.filter-group label {
  font-size: var(--text-sm);
  font-weight: var(--font-medium);
  color: var(--text-secondary);
}

.filter-group input,
.filter-group select {
  padding: var(--spacing-2) var(--spacing-3);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-default);
  font-size: var(--text-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  transition: border-color var(--duration-200) var(--ease-in-out);
}

.filter-group input:focus,
.filter-group select:focus {
  outline: none;
  border-color: var(--color-primary);
  box-shadow: var(--ring-primary);
}
.filter-group input:focus-visible,
.filter-group select:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.filter-actions {
  display: flex;
  gap: var(--spacing-2);
  padding-top: var(--spacing-3);
  border-top: 1px solid var(--border-subtle);
}

@media (max-width: 768px) {
  .filter-row {
    flex-direction: column;
  }

  .filter-group {
    min-width: 100%;
  }

  .filter-group-small {
    flex: 1;
  }

  .filter-actions {
    flex-wrap: wrap;
  }

  .filter-actions :deep(.aui-btn) {
    flex: 1;
  }
}
</style>
