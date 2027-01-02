<template>
  <div class="deduplication-manager">
    <div class="manager-header">
      <h3>
        <Icon name="copy" />
        {{ $t('knowledge.deduplication.title') }}
      </h3>
      <div class="header-actions">
        <BaseButton
          variant="primary"
          size="sm"
          @click="scanForIssues"
          :disabled="scanning"
          :loading="scanning"
          class="btn-scan"
        >
          <Icon name="search" v-if="!scanning" />
          {{ $t('knowledge.deduplication.scanForIssues') }}
        </BaseButton>
      </div>
    </div>

    <div v-if="notices.length" class="error-state" role="status" data-testid="deduplication-notices">
      <p v-for="notice in notices" :key="notice">{{ notice }}</p>
    </div>

    <!-- Scanning State -->
    <div v-if="scanning && !scanned" class="scanning-state">
      <Icon name="spinner" class="animate-spin" />
      {{ $t('knowledge.deduplication.scanningState') }}
    </div>

    <!-- Error State -->
    <div v-else-if="error" class="error-state">
      <Icon name="exclamation-circle" />
      {{ error }}
    </div>

    <!-- Results Display -->
    <div v-else-if="scanned" class="results-container">
      <!-- Duplicates Section -->
      <div class="section duplicates-section">
        <div class="section-header">
          <h4>
            <Icon name="clone" />
            {{ $t('knowledge.deduplication.duplicateDocuments') }}
          </h4>
          <span class="count-badge" :class="{ 'has-issues': duplicateStats.total_duplicates > 0 }">
            {{ duplicateStats.total_duplicates || 0 }} {{ $t('knowledge.deduplication.duplicates') }}
          </span>
        </div>

        <div v-if="duplicateStats.total_duplicates > 0" class="section-content">
          <div class="stats-summary">
            <div class="stat-item">
              <span class="stat-label">{{ $t('knowledge.deduplication.totalFactsScanned') }}</span>
              <span class="stat-value">{{ duplicateStats.total_facts_scanned }}</span>
            </div>
            <div class="stat-item">
              <span class="stat-label">{{ $t('knowledge.deduplication.duplicateGroups') }}</span>
              <span class="stat-value">{{ duplicateStats.duplicate_groups_found }}</span>
            </div>
            <div class="stat-item">
              <span class="stat-label">{{ $t('knowledge.deduplication.totalDuplicates') }}</span>
              <span class="stat-value warning">{{ duplicateStats.total_duplicates }}</span>
            </div>
          </div>

          <!-- Duplicate Groups Preview -->
          <div class="duplicates-list">
            <div
              v-for="(dup, index) in duplicateStats.duplicates"
              :key="index"
              class="duplicate-group"
            >
              <div class="group-header">
                <div class="group-title">
                  <Icon name="folder" />
                  <strong>{{ dup.category }}</strong>
                  <span class="separator">›</span>
                  {{ dup.title }}
                </div>
                <div class="group-count">
                  {{ dup.total_copies }} {{ $t('knowledge.deduplication.copies') }}
                  <span class="removed-count">{{ $t('knowledge.deduplication.toRemove', { count: dup.removed_count }) }}</span>
                </div>
              </div>
              <div class="group-details">
                <div class="kept-fact">
                  <Icon name="check-circle" />
                  {{ $t('knowledge.deduplication.keeping', { id: dup.kept_fact_id?.substring(0, 8) }) }}
                  <span class="timestamp">({{ formatDate(dup.kept_created_at) }})</span>
                </div>
              </div>
            </div>
          </div>

          <div class="action-buttons">
            <BaseButton
              variant="warning"
              @click="cleanupDuplicates"
              :disabled="cleaning"
              :loading="cleaning"
              class="btn-cleanup"
            >
              <Icon name="trash" v-if="!cleaning" />
              {{ cleaning ? $t('knowledge.deduplication.removingDuplicates') : $t('knowledge.deduplication.removeAllDuplicates') }}
            </BaseButton>
          </div>
        </div>
        <EmptyState
          v-else
          icon="check-circle"
          :message="$t('knowledge.deduplication.noDuplicatesFound')"
          variant="success"
        />
      </div>

      <!-- Orphans Section -->
      <div class="section orphans-section">
        <div class="section-header">
          <h4>
            <Icon name="unlink" />
            {{ $t('knowledge.deduplication.orphanedDocuments') }}
          </h4>
          <span class="count-badge" :class="{ 'has-issues': orphanStats.orphaned_count > 0 }">
            {{ orphanStats.orphaned_count || 0 }} {{ $t('knowledge.deduplication.orphans') }}
          </span>
        </div>

        <div v-if="orphanStats.orphaned_count > 0" class="section-content">
          <div class="stats-summary">
            <div class="stat-item">
              <span class="stat-label">{{ $t('knowledge.deduplication.factsChecked') }}</span>
              <span class="stat-value">{{ orphanStats.total_facts_checked }}</span>
            </div>
            <div class="stat-item">
              <span class="stat-label">{{ $t('knowledge.deduplication.orphanedFacts') }}</span>
              <span class="stat-value warning">{{ orphanStats.orphaned_count }}</span>
            </div>
          </div>

          <!-- Orphaned Facts List -->
          <div class="orphans-list">
            <div
              v-for="(orphan, index) in orphanStats.orphaned_facts"
              :key="index"
              class="orphan-item"
            >
              <div class="orphan-header">
                <Icon name="file" />
                <span class="orphan-title">{{ orphan.title }}</span>
              </div>
              <div class="orphan-details">
                <span class="orphan-category">{{ orphan.category }}</span>
                <span class="orphan-path">{{ orphan.file_path }}</span>
              </div>
            </div>
          </div>

          <div class="action-buttons">
            <BaseButton
              variant="error"
              @click="cleanupOrphans"
              :disabled="cleaning"
              :loading="cleaning"
              class="btn-cleanup"
            >
              <Icon name="trash" v-if="!cleaning" />
              {{ cleaning ? $t('knowledge.deduplication.removingOrphans') : $t('knowledge.deduplication.removeAllOrphans') }}
            </BaseButton>
          </div>
        </div>
        <p v-else-if="orphanStats.status === 'stopped'" class="error-state" data-testid="orphan-scan-stopped">
          {{ $t('knowledge.deduplication.orphanScanStopped') }}
        </p>
        <EmptyState
          v-else
          icon="check-circle"
          :message="$t('knowledge.deduplication.noOrphansFound')"
          variant="success"
        />
      </div>
    </div>

    <!-- Initial State -->
    <div v-else class="initial-state">
      <Icon name="info-circle" />
      <p>{{ $t('knowledge.deduplication.initialStateMessage') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { formatDate } from '@/utils/formatHelpers'
import EmptyState from '@/components/ui/EmptyState.vue'
import { BaseButton } from '@autobot/ui'
import { createLogger } from '@/utils/debugUtils'
import { useKnowledgeDeduplication } from '@/composables/knowledge/useKnowledgeDeduplication'

const logger = createLogger('DeduplicationManager')
const { t } = useI18n()
const { confirm } = useConfirmDialog()

const {
  duplicateStats,
  orphanStats,
  isScanning,
  isCleaning,
  scanDuplicates,
  scanOrphans,
  cleanupDuplicates: apiCleanupDuplicates,
  cleanupOrphans: apiCleanupOrphans,
} = useKnowledgeDeduplication()

// Local UI state
const scanning = isScanning
const cleaning = isCleaning
const scanned = ref(false)
const error = ref<string | null>(null)
const notices = ref<string[]>([])

// What a clean-up did not do, in words; shown above the fresh scan.
const noticesOf = (data: Awaited<ReturnType<typeof apiCleanupDuplicates>>): string[] => {
  const found: string[] = []
  if (data.status === 'stopped') found.push(t('knowledge.deduplication.orphanScanStopped'))
  else if (data.awaiting_confirmation) found.push(t('knowledge.deduplication.setChanged'))
  if (data.not_deleted?.length) found.push(t('knowledge.deduplication.notDeleted', { count: data.not_deleted.length }))
  if (data.incomplete?.length) found.push(t('knowledge.deduplication.incomplete', { count: data.incomplete.length }))
  return found
}

// Scan for both duplicates and orphans
const scanForIssues = async () => {
  scanned.value = false
  error.value = null
  notices.value = []

  try {
    const dupData = await scanDuplicates()
    if (dupData.status !== 'success') {
      throw new Error('Failed to scan for duplicates')
    }

    const orphanData = await scanOrphans()
    if (orphanData.status !== 'success' && orphanData.status !== 'stopped') {
      throw new Error('Failed to scan for orphans')
    }

    scanned.value = true
  } catch (err) {
    logger.error('Error scanning for issues:', err)
    error.value = `Error scanning: ${err}`
  }
}

// Cleanup duplicates
const cleanupDuplicates = async () => {
  if (!(await confirm({ title: t('common.confirm'), message: t('knowledge.deduplication.confirmRemoveDuplicates', { count: duplicateStats.value.total_duplicates }) }))) {
    return
  }

  error.value = null

  try {
    const data = await apiCleanupDuplicates()
    if (data.status === 'success' || data.status === 'stopped') {
      logger.info(`Removed ${data.deleted_count} duplicates`)
      await scanForIssues()
      notices.value = noticesOf(data)
    } else {
      error.value = `Failed to remove duplicates: ${data.message || 'Unknown error'}`
    }
  } catch (err) {
    logger.error('Error removing duplicates:', err)
    error.value = `Error removing duplicates: ${err}`
  }
}

// Cleanup orphans
const cleanupOrphans = async () => {
  if (!(await confirm({ title: t('common.confirm'), message: t('knowledge.deduplication.confirmRemoveOrphans', { count: orphanStats.value.orphaned_count }) }))) {
    return
  }

  error.value = null

  try {
    const data = await apiCleanupOrphans()
    if (data.status === 'success' || data.status === 'stopped') {
      logger.info(`Removed ${data.deleted_count} orphans`)
      await scanForIssues()
      notices.value = noticesOf(data)
    } else {
      error.value = `Failed to remove orphans: ${data.message || 'Unknown error'}`
    }
  } catch (err) {
    logger.error('Error removing orphans:', err)
    error.value = `Error removing orphans: ${err}`
  }
}
</script>

<style scoped>
/** Issue #704: Migrated to design tokens */
.deduplication-manager {
  background: var(--bg-primary);
  border-radius: var(--radius-lg);
  padding: var(--spacing-6);
  box-shadow: var(--shadow-sm);
  margin-bottom: var(--spacing-6);
}

.manager-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-6);
  padding-bottom: var(--spacing-4);
  border-bottom: 2px solid var(--border-subtle);
}

.manager-header h3 {
  margin: var(--spacing-0);
  font-size: var(--text-xl);
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

/* Button styling handled by BaseButton component */

.scanning-state,
.error-state,
.initial-state {
  text-align: center;
  padding: var(--spacing-12) var(--spacing-4);
  color: var(--text-secondary);
}

.scanning-state .icon,
.error-state .icon,
.initial-state .icon {
  width: var(--text-5xl);
  height: var(--text-5xl);
  margin-bottom: var(--spacing-4);
  display: block;
  margin-inline: auto;
}

.error-state {
  color: var(--alert-text);
}

.results-container {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-6);
}

.section {
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  overflow: hidden;
}

.section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-4);
  background: var(--bg-secondary);
  border-bottom: 1px solid var(--border-default);
}

.section-header h4 {
  margin: var(--spacing-0);
  font-size: var(--text-lg);
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.count-badge {
  padding: var(--spacing-1) var(--spacing-3);
  background: var(--color-success);
  color: var(--text-on-primary);
  border-radius: var(--radius-full);
  font-size: var(--text-sm);
  font-weight: var(--font-medium);
}

.count-badge.has-issues {
  background: var(--color-error);
}

.section-content {
  padding: var(--spacing-6);
}

.stats-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--spacing-4);
  margin-bottom: var(--spacing-6);
  padding: var(--spacing-4);
  background: var(--bg-secondary);
  border-radius: var(--radius-md);
}

.stat-item {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}

.stat-label {
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.stat-value {
  font-size: var(--text-2xl);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
}

.stat-value.warning {
  color: var(--alert-text);
}

.duplicates-list,
.orphans-list {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
  margin-bottom: var(--spacing-6);
  max-height: 400px;
  overflow-y: auto;
}

.duplicate-group {
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  padding: var(--spacing-4);
  background: var(--color-error-bg);
}

.group-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-2);
}

.group-title {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  font-weight: var(--font-medium);
  color: var(--text-primary);
}

.separator {
  color: var(--text-tertiary);
}

.group-count {
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.removed-count {
  color: var(--alert-text);
  font-weight: var(--font-medium);
}

.group-details {
  padding-left: var(--spacing-6);
}

.kept-fact {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  font-size: var(--text-sm);
  color: var(--ok-fg);
}

.kept-fact .icon {
  color: var(--ok-fg);
}

.timestamp {
  color: var(--text-secondary);
  margin-left: var(--spacing-2);
}

.orphan-item {
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  padding: var(--spacing-4);
  background: var(--color-warning-bg);
}

.orphan-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-2);
  font-weight: var(--font-medium);
  color: var(--warn-fg);
}

.orphan-details {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
  padding-left: var(--spacing-6);
  font-size: var(--text-sm);
}

.orphan-category {
  color: var(--warn-fg);
  font-weight: var(--font-medium);
}

.orphan-path {
  color: var(--text-secondary);
  font-family: var(--font-mono);
}

.action-buttons {
  display: flex;
  gap: var(--spacing-4);
  justify-content: flex-end;
}

/* Button styling handled by BaseButton component */
</style>
