<template>
  <div class="cleanup-statistics">
    <div class="section-header">
      <div class="header-content">
        <h4><Icon name="broom" /> {{ $t('knowledge.cleanup.title') }}</h4>
        <p class="header-description">
          {{ $t('knowledge.cleanup.description') }}
        </p>
      </div>
    </div>

    <div class="cleanup-content">
      <!-- Cleanup Options -->
      <div class="cleanup-options">
        <div class="option-item">
          <label class="option-checkbox">
            <input type="checkbox" v-model="options.removeEmpty" />
            <span class="checkmark"></span>
            <span class="option-text">
              <strong>{{ $t('knowledge.cleanup.removeEmptyFacts') }}</strong>
              <small>{{ $t('knowledge.cleanup.removeEmptyFactsDesc') }}</small>
            </span>
          </label>
        </div>

        <div class="option-item">
          <label class="option-checkbox">
            <input type="checkbox" v-model="options.removeOrphanedTags" />
            <span class="checkmark"></span>
            <span class="option-text">
              <strong>{{ $t('knowledge.cleanup.removeOrphanedTags') }}</strong>
              <small>{{ $t('knowledge.cleanup.removeOrphanedTagsDesc') }}</small>
            </span>
          </label>
        </div>

        <div class="option-item">
          <label class="option-checkbox">
            <input type="checkbox" v-model="options.fixMetadata" />
            <span class="checkmark"></span>
            <span class="option-text">
              <strong>{{ $t('knowledge.cleanup.fixMetadataIssues') }}</strong>
              <small>{{ $t('knowledge.cleanup.fixMetadataIssuesDesc') }}</small>
            </span>
          </label>
        </div>
      </div>

      <!-- Scan Results -->
      <div v-if="scanResult" class="scan-results">
        <h5>{{ $t('knowledge.cleanup.scanResults') }}</h5>
        <div class="results-grid">
          <div class="result-item" :class="{ 'has-issues': scanResult.issues_found.empty_facts > 0 }">
            <span class="result-icon"><Icon name="file" /></span>
            <span class="result-value">{{ scanResult.issues_found.empty_facts || 0 }}</span>
            <span class="result-label">{{ $t('knowledge.cleanup.emptyFacts') }}</span>
          </div>

          <div class="result-item" :class="{ 'has-issues': scanResult.issues_found.orphaned_tags > 0 }">
            <span class="result-icon"><Icon name="tags" /></span>
            <span class="result-value">{{ scanResult.issues_found.orphaned_tags || 0 }}</span>
            <span class="result-label">{{ $t('knowledge.cleanup.orphanedTags') }}</span>
          </div>

          <div class="result-item" :class="{ 'has-issues': scanResult.issues_found.malformed_metadata > 0 }">
            <span class="result-icon"><Icon name="code" /></span>
            <span class="result-value">{{ scanResult.issues_found.malformed_metadata || 0 }}</span>
            <span class="result-label">{{ $t('knowledge.cleanup.metadataIssues') }}</span>
          </div>

          <div class="result-item total">
            <span class="result-icon"><Icon name="exclamation-triangle" /></span>
            <span class="result-value">{{ getTotalIssues }}</span>
            <span class="result-label">{{ $t('knowledge.cleanup.totalIssues') }}</span>
          </div>
        </div>
      </div>

      <!-- Actions -->
      <div class="cleanup-actions">
        <BaseButton
          variant="secondary"
          @click="runDryScan"
          :disabled="isScanning || isCleaning"
          :loading="isScanning"
        >
          <Icon name="search" v-if="!isScanning" />
          {{ isScanning ? $t('knowledge.cleanup.scanning') : $t('knowledge.cleanup.scanForIssues') }}
        </BaseButton>

        <BaseButton
          variant="warning"
          @click="runCleanup"
          :disabled="!scanResult || getTotalIssues === 0 || isCleaning || isScanning"
          :loading="isCleaning"
        >
          <Icon name="broom" v-if="!isCleaning" />
          {{ isCleaning ? $t('knowledge.cleanup.cleaning') : $t('knowledge.cleanup.runCleanup') }}
        </BaseButton>
      </div>

      <MaintenanceProposalNotice v-if="proposal" :outcome="proposal" class="mt-4" />

      <!-- Status Messages -->
      <BaseAlert
        v-if="statusMessage"
        :key="statusMessage.id"
        class="mt-4"
        bordered
        :variant="statusMessage.type"
        :message="statusMessage.text"
        :auto-dismiss="statusAutoDismiss"
        dismissible
        :dismiss-label="$t('common.dismiss')"
        @dismiss="clearStatus"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import MaintenanceProposalNotice from '@/components/knowledge/MaintenanceProposalNotice.vue'
import type { MaintenanceOutcome } from '@/utils/maintenanceProposal'
import { useStatusMessage } from '@/composables/knowledge/useStatusMessage'
import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, BaseAlert, httpErrorText } from '@autobot/ui'
import { createLogger } from '@/utils/debugUtils'
import { useKnowledgeCleanupStats } from '@/composables/knowledge/useKnowledgeCleanupStats'
import type { CleanupOptions } from '@/composables/knowledge/useKnowledgeCleanupStats'

const logger = createLogger('CleanupStatistics')
const { t } = useI18n()

const emit = defineEmits<{
  (e: 'cleanup-complete', result: { action: string; details: string }): void
}>()

// Composable
const { scanResult, isScanning, isCleaning, scanForIssues, runCleanup: doCleanup } =
  useKnowledgeCleanupStats()

// State
const options = ref<CleanupOptions>({
  removeEmpty: true,
  removeOrphanedTags: true,
  fixMetadata: true,
})

const { statusMessage, showStatus, clearStatus, statusAutoDismiss } = useStatusMessage()
const proposal = ref<MaintenanceOutcome | null>(null)

// Computed
const getTotalIssues = computed(() => {
  if (!scanResult.value) return 0
  const issues = scanResult.value.issues_found
  return (issues.empty_facts || 0) + (issues.orphaned_tags || 0) + (issues.malformed_metadata || 0)
})

const runDryScan = async () => {
  if (isScanning.value || isCleaning.value) return

  clearStatus()
  proposal.value = null

  try {
    const result = await scanForIssues(options.value)
    const total =
      (result.issues_found.empty_facts || 0) +
      (result.issues_found.orphaned_tags || 0) +
      (result.issues_found.malformed_metadata || 0)

    if (total > 0) {
      showStatus('warning', t('knowledge.cleanup.foundIssues', { count: total }))
    } else {
      showStatus('success', t('knowledge.cleanup.noIssuesFound'))
    }
  } catch (error) {
    logger.error('Failed to scan for issues:', error)
    showStatus('error', httpErrorText(error, t('knowledge.cleanup.errorScan')))
  }
}

const runCleanup = async () => {
  if (isCleaning.value || isScanning.value) return
  if (!scanResult.value || getTotalIssues.value === 0) return

  const confirmed = window.confirm(
    t('knowledge.cleanup.confirmCleanup', { count: getTotalIssues.value }),
  )

  if (!confirmed) return

  clearStatus()
  proposal.value = null

  try {
    const outcome = await doCleanup(options.value)
    proposal.value = outcome

    if (outcome.state === 'proposed') {
      emit('cleanup-complete', {
        action: 'Knowledge Base Cleanup',
        details: t('knowledge.maintenanceProposal.proposed', { count: outcome.proposed }),
      })
    }
  } catch (error) {
    logger.error('Failed to run cleanup:', error)
    showStatus('error', httpErrorText(error, t('knowledge.cleanup.errorCleanup')))
  }
}
</script>

<style scoped>
/** Issue #704: Migrated to design tokens */
.cleanup-statistics {
  background: var(--bg-primary);
}

.section-header {
  padding: var(--spacing-5);
  border-bottom: 1px solid var(--border-default);
  background: var(--bg-secondary);
}

.section-header h4 {
  font-size: var(--text-lg);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin: 0 0 var(--spacing-1) 0;
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.header-description {
  color: var(--text-secondary);
  margin: var(--spacing-0);
  font-size: var(--text-sm);
}

.cleanup-content {
  padding: var(--spacing-5);
}

.cleanup-options {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
  margin-bottom: var(--spacing-6);
}

.option-item {
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  padding: var(--spacing-3) var(--spacing-4);
}

.option-checkbox {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  cursor: pointer;
  position: relative;
}

.option-checkbox input[type="checkbox"] {
  position: absolute;
  opacity: 0;
}

.checkmark {
  width: 1.25rem;
  height: 1.25rem;
  border: 2px solid var(--border-strong);
  border-radius: var(--radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.option-checkbox input:checked ~ .checkmark {
  background: var(--color-primary);
  border-color: var(--color-primary);
}

.option-checkbox input:checked ~ .checkmark::after {
  content: '\2713';
  color: var(--text-on-primary);
  font-size: var(--text-xs);
}

.option-text {
  display: flex;
  flex-direction: column;
}

.option-text strong {
  font-size: var(--text-sm);
  color: var(--text-primary);
}

.option-text small {
  font-size: var(--text-xs);
  color: var(--text-secondary);
}

.scan-results {
  background: var(--color-warning-bg);
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-lg);
  padding: var(--spacing-4);
  margin-bottom: var(--spacing-6);
}

.scan-results h5 {
  font-size: var(--text-sm);
  font-weight: var(--font-semibold);
  color: var(--color-warning);
  margin: 0 0 var(--spacing-4) 0;
}

.results-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: var(--spacing-3);
}

.result-item {
  background: var(--bg-primary);
  border: 1px solid var(--color-warning-border);
  border-radius: var(--radius-md);
  padding: var(--spacing-3);
  text-align: center;
}

.result-item.has-issues {
  border-color: var(--color-error);
  background: var(--color-error-bg);
}

.result-item.total {
  border-color: var(--color-warning);
  background: var(--color-warning-bg);
}

.result-icon {
  font-size: var(--text-xl);
  color: var(--text-secondary);
}

.result-item.has-issues .result-icon {
  color: var(--alert-text);
}

.result-value {
  display: block;
  font-size: var(--text-2xl);
  font-weight: var(--font-bold);
  color: var(--text-primary);
}

.result-label {
  font-size: var(--text-xs);
  color: var(--text-secondary);
}

.cleanup-actions {
  display: flex;
  gap: var(--spacing-4);
}

@media (max-width: 768px) {
  .results-grid {
    grid-template-columns: repeat(2, 1fr);
  }

  .cleanup-actions {
    flex-direction: column;
  }
}
</style>
