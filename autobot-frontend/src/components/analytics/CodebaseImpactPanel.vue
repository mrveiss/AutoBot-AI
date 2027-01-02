<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #13506: "what breaks if I change this" over the resolved code graph. -->
<template>
  <div class="impact-panel analytics-section">
    <AnalyticsSectionHeader
      icon="sitemap"
      :title="$t('analytics.codebase.impact.title')"
      :loading="loading"
      :refresh-reason="nodeId.trim() ? '' : $t('analytics.codebase.impact.needsNodeId')"
      :export-reason="lastRun ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      @refresh="run"
      @export="(fmt) => emit('export', fmt)"
    />
    <p class="section-hint">{{ $t('analytics.codebase.impact.hint') }}</p>

    <!-- #21366: the code graph this panel reads has one trigger; it is here, beside the answer that needs it. -->
    <CodeGraphRebuild :with-source-id="withSourceId" />

    <form class="impact-form" @submit.prevent="run">
      <input
        v-model="nodeId"
        type="text"
        class="impact-input"
        :placeholder="$t('analytics.codebase.impact.nodeIdPlaceholder')"
        :aria-label="$t('analytics.codebase.impact.nodeIdLabel')"
      />
      <BaseButton type="submit" variant="primary" :loading="loading" :disabled="loading || !nodeId.trim()">
        <template #icon-left><Icon name="search" /></template>
        {{ loading ? $t('analytics.codebase.impact.analyzing') : $t('analytics.codebase.impact.analyze') }}
      </BaseButton>
    </form>

    <div v-if="error" class="impact-error">
      <Icon name="exclamation-triangle" />
      <span>{{ error }}</span>
      <BaseButton variant="link" size="sm" @click="run">{{ $t('analytics.codebase.actions.retry') }}</BaseButton>
    </div>

    <!-- "The graph was never built" is a different answer from "no callers",
         and must not render as an empty result. -->
    <EmptyState
      v-else-if="notIndexed"
      icon="database"
      :title="$t('analytics.codebase.impact.notIndexedTitle')"
      :message="$t('analytics.codebase.impact.notIndexedBody')"
    />

    <SectionStatus v-else-if="loading" loading />

    <div v-else-if="result" class="impact-result">
      <!-- #13468: the whole point of the contract. A depth-capped or
           partially-resolved walk is a LOWER BOUND, and saying so has to be
           impossible to miss — a partial list shown as complete reads as
           evidence that nothing else is affected. -->
      <div v-if="isPartial" class="impact-partial" role="status">
        <Icon name="exclamation-triangle" />
        <div>
          <strong>{{ $t('analytics.codebase.impact.partialTitle') }}</strong>
          <p>
            {{
              result.depth_capped
                ? $t('analytics.codebase.impact.partialDepth', {
                    depth: result.max_depth,
                    frontier: result.depth_capped_frontier?.length ?? 0,
                  })
                : $t('analytics.codebase.impact.partialUnresolved', {
                    count: result.unresolved_edge_count ?? 0,
                  })
            }}
          </p>
        </div>
      </div>

      <div class="impact-summary">
        <div class="impact-metric">
          <span class="metric-value">{{ callerCount }}</span>
          <span class="metric-label">
            {{ isPartial
              ? $t('analytics.codebase.impact.callersAtLeast')
              : $t('analytics.codebase.impact.callers') }}
          </span>
        </div>
        <div class="impact-metric">
          <span class="metric-value">{{ result.resolved_edge_count ?? 0 }}</span>
          <span class="metric-label">{{ $t('analytics.codebase.impact.edgesResolved') }}</span>
        </div>
        <!-- Reported beside the resolved count, never folded into one score. -->
        <div class="impact-metric" :class="{ warn: (result.unresolved_edge_count ?? 0) > 0 }">
          <span class="metric-value">{{ result.unresolved_edge_count ?? 0 }}</span>
          <span class="metric-label">{{ $t('analytics.codebase.impact.edgesUnresolved') }}</span>
        </div>
        <div class="impact-metric">
          <span class="metric-value">{{ result.depth_reached ?? 0 }}/{{ result.max_depth ?? 0 }}</span>
          <span class="metric-label">{{ $t('analytics.codebase.impact.depth') }}</span>
        </div>
      </div>

      <div v-if="callerCount > 0" class="impact-list">
        <h4>{{ $t('analytics.codebase.impact.callersHeading') }}</h4>
        <ul>
          <li v-for="id in result.reached" :key="id"><code>{{ id }}</code></li>
        </ul>
      </div>
      <EmptyState
        v-else
        icon="check-circle"
        :title="$t('analytics.codebase.impact.noCallersTitle')"
        :message="$t('analytics.codebase.impact.noCallersBody')"
      />

      <details v-if="(result.unresolved_edge_count ?? 0) > 0" class="impact-skipped">
        <summary>
          {{ $t('analytics.codebase.impact.skippedHeading', { count: result.unresolved_edge_count }) }}
        </summary>
        <ul>
          <li v-for="(edge, i) in result.skipped_edges" :key="i">
            <code>{{ JSON.stringify(edge) }}</code>
          </li>
        </ul>
      </details>
    </div>

    <EmptyState v-else icon="sitemap" :message="$t('analytics.codebase.sectionHeader.impactNotRun')" />
  </div>
</template>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import CodeGraphRebuild from '@/components/analytics/CodeGraphRebuild.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import { ref, watch } from 'vue'
import { useImpactAnalysis } from '@/composables/analytics/useImpactAnalysis'
import type { ImpactRun } from '@/composables/analytics/resultExports'

// The route requires the code source (#21010); the view that owns the source selection scopes the call.
const props = defineProps<{ withSourceId: (url: string) => string }>()

const emit = defineEmits<{ run: [run: ImpactRun | null]; export: [format: 'md' | 'json'] }>()

const nodeId = ref('')
const { lastRun, loading, error, result, notIndexed, isPartial, callerCount, analyze } = useImpactAnalysis({
  withSourceId: props.withSourceId,
})

watch(lastRun, (value) => emit('run', value))

async function run(): Promise<void> {
  await analyze(nodeId.value)
}
</script>

<style scoped>
.impact-panel {
  padding: var(--spacing-md, 1rem) 0;
}

.section-hint {
  color: var(--text-secondary);
  margin-bottom: var(--spacing-md, 1rem);
}

.impact-form {
  display: flex;
  gap: var(--spacing-sm, 0.5rem);
  margin-bottom: var(--spacing-md, 1rem);
}

.impact-input {
  flex: 1;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: 6px;
  background: var(--color-bg);
  color: var(--text-primary);
  font-family: var(--font-mono, monospace);
}

.impact-error {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.75rem 1rem;
  border: 1px solid var(--color-danger);
  border-radius: 6px;
  color: var(--alert-text);
}

/* Deliberately loud: this is the difference between a complete answer and a
   lower bound, and it is the one thing a reader must not skim past. */
.impact-partial {
  display: flex;
  gap: 0.75rem;
  padding: 0.75rem 1rem;
  margin-bottom: var(--spacing-md, 1rem);
  border-left: 4px solid var(--color-warning);
  background: var(--bg-secondary);
  border-radius: 4px;
}

.impact-partial p {
  margin: 0.25rem 0 0;
  color: var(--text-secondary);
}

.impact-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: var(--spacing-sm, 0.5rem);
  margin-bottom: var(--spacing-md, 1rem);
}

.impact-metric {
  padding: 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: 6px;
  text-align: center;
}

.impact-metric.warn {
  border-color: var(--color-warning);
}

.metric-value {
  display: block;
  font-size: var(--text-2xl);
  font-weight: 600;
}

.metric-label {
  display: block;
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.impact-list ul,
.impact-skipped ul {
  list-style: none;
  padding: 0;
  margin: 0.5rem 0 0;
  max-height: 320px;
  overflow-y: auto;
}

.impact-list li,
.impact-skipped li {
  padding: 0.25rem 0;
  border-bottom: 1px solid var(--border-default);
  word-break: break-all;
}

.impact-skipped {
  margin-top: var(--spacing-md, 1rem);
}

.impact-skipped summary {
  cursor: pointer;
  color: var(--text-secondary);
}
</style>
