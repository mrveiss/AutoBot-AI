<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #1579: Extracted from CodebaseAnalytics.vue — Header with action buttons -->
<template>
  <div class="analytics-header">
    <div class="header-content">
      <h2><Icon name="code" /> {{ $t('analytics.codebase.title') }}</h2>
      <div class="header-controls">
        <router-link :to="{ name: 'analytics-codebase' }" class="btn-back">
          <Icon name="arrow-left" />
          {{ $t('analytics.codebase.buttons.backToProjects') }}
        </router-link>

        <BaseButton variant="success" @click="emit('index-codebase')" :disabled="analyzing">
          <Icon :name="analyzing ? 'spinner' : 'database'" :spin="analyzing" />
          {{ analyzing ? $t('analytics.codebase.buttons.indexing') : $t('analytics.codebase.buttons.indexCodebase') }}
        </BaseButton>
        <BaseButton
          variant="error"
          v-if="analyzing || scanRunnerRunning"
          :disabled="stopDisabled"
          @click="emit('stop')"
        >
          <Icon name="stop-circle" />
          {{ $t('analytics.codebase.actions.stop') }}
        </BaseButton>
        <BaseButton @click="emit('run-full-analysis')" :disabled="analyzing || (!rootPath && !selectedSource)">
          <Icon :name="analyzing ? 'spinner' : 'chart-bar'" :spin="analyzing" />
          {{ analyzing ? $t('analytics.codebase.buttons.analyzing') : $t('analytics.codebase.buttons.analyzeAll') }}
        </BaseButton>

        <!-- Enhanced Debug Controls -->
        <div class="debug-controls" style="margin-top: 10px; display: flex; gap: 10px; flex-wrap: wrap;">
          <button @click="emit('test-declarations')" class="btn-debug btn-debug-success">{{ $t('analytics.codebase.buttons.testDeclarations') }}</button>
          <button @click="emit('test-duplicates')" class="btn-debug btn-debug-warning">{{ $t('analytics.codebase.buttons.testDuplicates') }}</button>
          <button @click="emit('test-hardcodes')" class="btn-debug btn-debug-error">{{ $t('analytics.codebase.buttons.testHardcodes') }}</button>
          <button @click="emit('test-npu')" class="btn-debug btn-debug-purple">{{ $t('analytics.codebase.buttons.testNpu') }}</button>
          <button @click="emit('test-data-state')" class="btn-debug btn-debug-info">{{ $t('analytics.codebase.buttons.debugState') }}</button>
          <button @click="emit('reset-state')" class="btn-debug btn-debug-orange">{{ $t('analytics.codebase.buttons.resetState') }}</button>
          <button @click="emit('test-all-endpoints')" class="btn-debug btn-debug-cyan">{{ $t('analytics.codebase.buttons.testAllApis') }}</button>
          <!-- Issue #527: API Endpoint Checker -->
          <button @click="emit('api-coverage')" :disabled="loadingApiEndpoints" class="btn-debug btn-debug-indigo">
            <Icon :name="loadingApiEndpoints ? 'spinner' : 'plug'" :spin="loadingApiEndpoints" />
            {{ loadingApiEndpoints ? $t('analytics.codebase.buttons.scanning') : $t('analytics.codebase.buttons.apiCoverage') }}
          </button>
          <!-- Code Intelligence / Anti-Pattern Detection -->
          <button @click="emit('code-smells')" :disabled="analyzingCodeSmells" class="btn-debug btn-debug-pink">
            <Icon :name="analyzingCodeSmells ? 'spinner' : 'bug'" :spin="analyzingCodeSmells" />
            {{ analyzingCodeSmells ? $t('analytics.codebase.buttons.scanning') : $t('analytics.codebase.buttons.codeSmells') }}
          </button>
          <button @click="emit('health-score')" :disabled="analyzingCodeSmells" class="btn-debug btn-debug-violet">
            <Icon name="heartbeat" /> {{ $t('analytics.codebase.buttons.healthScore') }}
          </button>
          <button @click="emit('export-report')" :disabled="exportingReport" class="btn-debug btn-debug-secondary">
            <Icon :name="exportingReport ? 'spinner' : 'file-export'" :spin="exportingReport" />
            {{ exportingReport ? $t('analytics.codebase.buttons.exporting') : $t('analytics.codebase.buttons.exportReport') }}
          </button>
          <button @click="emit('clear-cache')" :disabled="clearingCache" class="btn-debug btn-debug-brown">
            <Icon :name="clearingCache ? 'spinner' : 'trash-alt'" :spin="clearingCache" />
            {{ clearingCache ? $t('analytics.codebase.buttons.clearing') : $t('analytics.codebase.buttons.clearCache') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Analytics Header Controls Component
 *
 * Header bar with primary actions (index, analyze, stop) and debug
 * buttons for the codebase analytics dashboard.
 *
 * Issue #1579: Extracted from CodebaseAnalytics.vue
 */

import Icon from '@/components/ui/Icon.vue'
import type { CodeSource } from '@/types/analytics'

defineProps<{
  analyzing: boolean
  /** Nothing cancellable yet: this source is only queued, and cancel would stop another source's job (#20513). */
  stopDisabled?: boolean
  rootPath: string
  selectedSource: CodeSource | null
  scanRunnerRunning: boolean
  loadingApiEndpoints: boolean
  analyzingCodeSmells: boolean
  exportingReport: boolean
  clearingCache: boolean
}>()

const emit = defineEmits<{
  'index-codebase': []
  'run-full-analysis': []
  'stop': []
  'test-declarations': []
  'test-duplicates': []
  'test-hardcodes': []
  'test-npu': []
  'test-data-state': []
  'reset-state': []
  'test-all-endpoints': []
  'api-coverage': []
  'code-smells': []
  'health-score': []
  'export-report': []
  'clear-cache': []
}>()
</script>

<style scoped>
.analytics-header {
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  padding: var(--spacing-5);
  margin-bottom: var(--spacing-6);
  box-shadow: var(--shadow-lg);
}

.header-content h2 {
  margin: var(--spacing-0) var(--spacing-0) var(--spacing-4) var(--spacing-0);
  color: var(--text-on-primary);
  font-size: 1.5em;
  font-weight: var(--font-semibold);
}

.header-controls {
  display: flex;
  gap: var(--spacing-3);
  align-items: center;
  flex-wrap: wrap;
}

.btn-debug {
  padding: var(--spacing-2-5) var(--spacing-5);
  border: none;
  border-radius: var(--radius-lg);
  font-weight: var(--font-semibold);
  cursor: pointer;
  transition: var(--transition-all);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.btn-back {
  display: inline-flex;
  align-items: center;
  gap: var(--spacing-2);
  color: var(--text-secondary);
  text-decoration: none;
  font-size: var(--text-sm);
  padding: var(--spacing-1-5) var(--spacing-3);
  border-radius: var(--radius-md);
  transition: color var(--duration-200), background var(--duration-200);
}

.btn-back:hover {
  color: var(--color-info);
  background: var(--bg-tertiary);
}

.debug-controls {
  width: 100%;
  padding-top: var(--spacing-3);
  border-top: 1px solid rgba(255, 255, 255, 0.1);
}

.btn-debug {
  font-size: 0.85em;
  font-weight: 500;
  transition: all var(--duration-200);
}

.btn-debug:hover {
  transform: translateY(-1px);
  box-shadow: var(--shadow-md);
}
</style>
