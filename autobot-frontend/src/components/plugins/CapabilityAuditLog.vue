<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!-- Issue #9049 - Plugin capability audit log -->

<template>
  <div class="capability-audit-log">
    <div class="audit-header">
      <h2>{{ $t('plugins.capabilities.auditLogTitle') }}</h2>
      <div class="audit-controls">
        <input
          v-model="filterPluginName"
          type="text"
          class="filter-input"
          :placeholder="$t('plugins.capabilities.filterByPlugin')"
        />
        <button class="btn-refresh" @click="fetchAuditLog" :disabled="loading">
          <Icon name="refresh" class="refresh-icon" :class="{ spinning: loading }" />
        </button>
      </div>
    </div>

    <div v-if="loading && entries.length === 0" class="loading-state">
      <Icon name="spinner" size="lg" :stroke-width="4" class="spinner" />
      <span>{{ $t('plugins.capabilities.loadingAudit') }}</span>
    </div>

    <div v-else-if="error" class="error-banner">
      <Icon name="exclamation-circle" />
      <span>{{ error }}</span>
    </div>

    <div v-else-if="filteredEntries.length === 0" class="empty-state">
      <Icon name="file-alt" :stroke-width="1.5" class="empty-icon" />
      <p>{{ $t('plugins.capabilities.noAuditEntries') }}</p>
    </div>

    <div v-else>
      <BaseTable
        :columns="auditColumns"
        :rows="auditRows"
        :row-variant="auditVariant"
        size="compact"
        :aria-label="$t('plugins.capabilities.auditLogTitle')"
      >
        <template #cell-granted="{ row }">
          <BaseBadge size="sm" :variant="row.granted ? 'success' : 'error'">
            {{ row.granted ? $t('plugins.capabilities.granted') : $t('plugins.capabilities.denied') }}
          </BaseBadge>
        </template>
      </BaseTable>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseTable, type BaseTableColumn, type TableRow, type TableRowVariant } from '@autobot/ui'
import { usePlugins, type PluginAuditEntry } from '@/composables/usePlugins'
import { createDateFormatter } from '@/utils/formatHelpers'
import Icon from '@/components/ui/Icon.vue'

const { getAuditLog } = usePlugins()
const { t } = useI18n()

const loading = ref(false)
const error = ref<string | null>(null)
const entries = ref<PluginAuditEntry[]>([])
const filterPluginName = ref('')

// #17562: the audit log is the kit table; the status cell is a kit badge.
const auditColumns = computed<BaseTableColumn[]>(() => [
  { key: 'when', label: t('plugins.capabilities.timestamp'), monospace: true },
  { key: 'plugin_name', label: t('plugins.capabilities.plugin') },
  { key: 'capability', label: t('plugins.capabilities.capability'), monospace: true },
  { key: 'operation', label: t('plugins.capabilities.operation') },
  { key: 'granted', label: t('plugins.capabilities.status') },
])
const auditRows = computed(() =>
  filteredEntries.value.map((entry, index) => ({ ...entry, id: index, when: formatTimestamp(entry.timestamp) })),
)
// #19640: a denied row is what an audit reader scans for.
const auditVariant = (row: TableRow): TableRowVariant | undefined => (row.granted ? undefined : 'error')

const filteredEntries = computed(() => {
  if (!filterPluginName.value) {
    return entries.value
  }
  const filter = filterPluginName.value.toLowerCase()
  return entries.value.filter(entry =>
    entry.plugin_name.toLowerCase().includes(filter)
  )
})

async function fetchAuditLog() {
  loading.value = true
  error.value = null
  try {
    const data = await getAuditLog(100)
    entries.value = data
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to fetch audit log'
  } finally {
    loading.value = false
  }
}

const formatTimestamp = createDateFormatter()

onMounted(() => {
  fetchAuditLog()
})
</script>

<style scoped>
.capability-audit-log {
  display: flex;
  flex-direction: column;
  gap: 1.5rem;
}

.audit-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 1rem;
}

.audit-header h2 {
  margin: 0;
  font-size: var(--text-xl);
  font-weight: 600;
  color: var(--text-primary);
}

.audit-controls {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.filter-input {
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background-color: var(--bg-primary);
  color: var(--text-primary);
  font-size: var(--text-sm);
  min-width: 200px;
}

.filter-input:focus {
  outline: none;
  border-color: var(--color-primary);
}

.btn-refresh {
  display: flex;
  padding: 0.5rem;
  background: none;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  cursor: pointer;
  color: var(--text-secondary);
  transition: all 0.2s;
}

.btn-refresh:hover:not(:disabled) {
  background-color: var(--color-background-hover);
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.btn-refresh:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.refresh-icon {
  width: var(--spacing-5);
  height: var(--spacing-5);
}

.refresh-icon.spinning {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

.loading-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0.75rem;
  padding: 3rem;
  color: var(--text-secondary);
}

.spinner {
  width: var(--spacing-6);
  height: var(--spacing-6);
  animation: spin 1s linear infinite;
}

.error-banner {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 1rem;
  background-color: rgba(239, 68, 68, 0.1);
  border: 1px solid rgba(239, 68, 68, 0.3);
  border-radius: var(--radius-md);
  color: var(--alert-text);
}

.error-banner svg {
  width: var(--spacing-5);
  height: var(--spacing-5);
  flex-shrink: 0;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 3rem;
  color: var(--text-secondary);
}

svg.empty-icon {
  width: var(--spacing-12);
  height: var(--spacing-12);
  margin-bottom: 1rem;
  opacity: 0.5;
}
</style>
