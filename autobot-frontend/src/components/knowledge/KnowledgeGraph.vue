<template>
  <div class="knowledge-graph" :class="{ 'fullscreen': isFullscreen }">
    <!-- Header Section -->
    <div class="graph-header">
      <div class="header-content">
        <h3><Icon name="project-diagram" /> {{ $t('knowledge.graph.title') }}</h3>
        <p class="header-description">{{ $t('knowledge.graph.description') }}</p>
      </div>
      <div class="header-actions">
        <button
          @click="refreshGraph"
          :disabled="isLoading"
          class="action-btn refresh"
          :title="$t('knowledge.graph.refreshGraphData')"
        >
          <Icon name="sync" />
          {{ $t('knowledge.graph.refresh') }}
        </button>
        <button
          v-if="viewMode === '2d'"
          @click="toggleLayout"
          class="action-btn"
          :title="$t('knowledge.graph.toggleLayout')"
        >
          <Icon name="th" />
          {{ layoutMode === 'force' ? $t('knowledge.graph.grid') : $t('knowledge.graph.force') }}
        </button>
        <button
          v-if="viewMode === '2d'"
          @click="fitGraph"
          class="action-btn"
          :title="$t('knowledge.graph.fitGraphToView')"
        >
          <Icon name="expand" />
          {{ $t('knowledge.graph.fit') }}
        </button>
        <button
          @click="toggleViewMode"
          class="action-btn view-mode-btn"
          :class="{ active: viewMode === '3d' }"
          :title="viewMode === '2d' ? $t('knowledge.graph.switchTo3d') : $t('knowledge.graph.switchTo2d')"
        >
          <Icon :name="viewMode === '2d' ? 'cube' : 'project-diagram'" />
          {{ viewMode === '2d' ? $t('knowledge.graph.label3d') : $t('knowledge.graph.label2d') }}
        </button>
        <button
          @click="showCleanupPanel = !showCleanupPanel"
          class="action-btn cleanup"
          :class="{ active: showCleanupPanel }"
          :title="$t('knowledge.graph.cleanupOrphanedEntities')"
        >
          <Icon name="broom" />
          {{ $t('knowledge.graph.cleanup') }}
        </button>
      </div>
    </div>

    <!-- Memory Orphan Cleanup Panel (Issue #547) -->
    <transition name="slide-down">
      <div v-if="showCleanupPanel" class="cleanup-panel-wrapper">
        <MemoryOrphanManager @cleanup-complete="handleCleanupComplete" />
      </div>
    </transition>

    <!-- Error Notification -->
    <div v-if="errorMessage" class="error-notification" role="alert">
      <Icon name="exclamation-circle" />
      <span>{{ errorMessage }}</span>
      <button @click="clearError()" class="close-btn">
        <Icon name="times" />
      </button>
    </div>

    <!-- Controls Section -->
    <div class="graph-controls">
      <!-- Search -->
      <div class="control-group search-group">
        <label for="entity-search">
          <Icon name="search" />
        </label>
        <input
          id="entity-search"
          v-model="searchQuery"
          type="text"
          :placeholder="$t('knowledge.graph.searchPlaceholder')"
          @input="handleSearch"
        />
        <button
          v-if="searchQuery"
          @click="clearSearch"
          class="clear-btn"
          :title="$t('knowledge.graph.clearSearch')"
        >
          <Icon name="times" />
        </button>
      </div>

      <!-- Filter by Type -->
      <div class="control-group">
        <label for="type-filter">{{ $t('knowledge.graph.typeFilter') }}</label>
        <select id="type-filter" v-model="selectedType" @change="filterEntities">
          <option value="">{{ $t('knowledge.graph.allTypes') }}</option>
          <option v-for="type in entityTypes" :key="type" :value="type">
            {{ formatTypeName(type) }}
          </option>
        </select>
      </div>

      <!-- Depth Control -->
      <div class="control-group">
        <label for="depth-control">{{ $t('knowledge.graph.depthControl') }}</label>
        <select id="depth-control" v-model.number="graphDepth" @change="refreshGraph">
          <option :value="1">{{ $t('knowledge.graph.level1') }}</option>
          <option :value="2">{{ $t('knowledge.graph.level2') }}</option>
          <option :value="3">{{ $t('knowledge.graph.level3') }}</option>
        </select>
      </div>

      <!-- Stats Summary -->
      <div class="stats-summary">
        <span class="stat">
          <Icon name="circle" class="node-icon" />
          {{ filteredEntities.length }} {{ $t('knowledge.graph.entitiesStat') }}
        </span>
        <span class="stat">
          <Icon name="link" class="edge-icon" />
          {{ relationCount }} {{ $t('knowledge.graph.relationsStat') }}
        </span>
      </div>
    </div>

    <!-- A drawn graph can still lack a whole store; the failure toast above lasts 5s, so keep this on screen (#17612). -->
    <div v-if="graphIsPartial && entities.length > 0" class="error-notification" role="status">
      <Icon name="exclamation-triangle" />
      <span>
        {{ $t('knowledge.graph.partialGraph', {
          sources: failedSources.map((source) => sourceLabel(source.key)).join(', '),
        }) }}
      </span>
      <button @click="refreshGraph" class="btn-link">{{ $t('knowledge.graph.retry') }}</button>
    </div>

    <KnowledgeGraphMoreFacts v-if="hasMoreFacts" :loading="isLoadingMore" @more="loadMoreFacts().then(updateCytoscapeElements)" />
    <!-- Loading State -->
    <div v-if="isLoading" class="loading-state">
      <div class="spinner">
        <Icon name="circle-notch" class="animate-spin" />
      </div>
      <p>{{ $t('knowledge.graph.loadingGraph') }}</p>
    </div>

    <!-- Nothing to draw. WHY decides the words: a store that holds nothing
         invites you to create an entity, a store that could not be read is a
         failure to report, and the two used to share this one screen (#17612).
         Either way the per-store lines below state what was read and what it
         held, so the claim is checkable rather than asserted. -->
    <div
      v-else-if="entities.length === 0 && !isLoading"
      class="empty-state"
    >
      <div class="empty-icon">
        <Icon :name="failedSources.length > 0 ? 'exclamation-triangle' : 'project-diagram'" />
      </div>
      <h4>
        {{ graphIsEmpty
          ? $t('knowledge.graph.noEntitiesFound')
          : $t('knowledge.graph.sourcesUnreadable') }}
      </h4>
      <p>
        {{ graphIsEmpty
          ? $t('knowledge.graph.noEntitiesHint')
          : $t('knowledge.graph.sourcesUnreadableHint') }}
      </p>
      <!-- `p`, not a styled list: `.empty-state p` already defines exactly this
           treatment, and a new class here costs a slot on a shrink-only ratchet
           that counts class-selector occurrences tree-wide (#12730/#12731). -->
      <p v-for="source in graphSources" :key="source.key">
        {{ source.ok
          ? $t('knowledge.graph.sourceHeld', { source: sourceLabel(source.key), count: source.count })
          : $t('knowledge.graph.sourceFailed', {
            source: sourceLabel(source.key),
            reason: source.error || $t('knowledge.graph.reasonUnknown'),
          }) }}
      </p>
      <button
        v-if="failedSources.length > 0"
        @click="refreshGraph"
        class="action-btn primary"
      >
        <Icon name="sync" />
        {{ $t('knowledge.graph.retry') }}
      </button>
      <button v-else @click="showCreateModal = true" class="action-btn primary">
        <Icon name="plus" />
        {{ $t('knowledge.graph.createEntity') }}
      </button>
    </div>

    <!-- 2D Cytoscape Graph Container (#5234: lazy-loaded on demand) -->
    <div v-else-if="viewMode === '2d'" class="graph-container">
      <div v-if="cytoscapeLoading && !cy" class="cytoscape-loading">
        <div class="loading-spinner"></div>
        <span>{{ $t('knowledge.graph.loadingVisualization', 'Loading visualization library...') }}</span>
      </div>
      <div v-else-if="cytoscapeError" class="chart-error">
        <span class="error-icon">!</span>
        <span>{{ cytoscapeError }}</span>
        <button @click="retryCytoscape" class="btn-link">{{ $t('knowledge.graph.retry', 'Retry') }}</button>
      </div>
      <div ref="cytoscapeContainer" class="cytoscape-container"></div>

      <!-- Zoom Controls (2D only) -->
      <div class="zoom-controls">
        <button @click="zoomIn" :title="$t('knowledge.graph.zoomIn')">
          <Icon name="plus" />
        </button>
        <span class="zoom-level">{{ Math.round(zoomLevel * 100) }}%</span>
        <button @click="zoomOut" :title="$t('knowledge.graph.zoomOut')">
          <Icon name="minus" />
        </button>
        <button @click="fitGraph" :title="$t('knowledge.graph.fitToView')">
          <Icon name="expand" />
        </button>
        <span class="control-separator">|</span>
        <button @click="toggleFullscreen" :title="isFullscreen ? $t('knowledge.graph.exitFullscreen') : $t('knowledge.graph.fullscreen')">
          <Icon :name="isFullscreen ? 'compress' : 'expand-arrows-alt'" />
        </button>
      </div>
    </div>

    <!-- 3D Force Graph Container (Issue #3330, Issue #3997 - lazy load) -->
    <div v-else class="graph-container">
      <Suspense>
        <template #default>
          <KnowledgeGraph3D
            :entities="filteredEntities"
            :edges="graphEdges"
            @entity-selected="(e) => { selectedEntity = e; emit('entity-selected', e) }"
          />
        </template>
        <template #fallback>
          <div class="graph3d-loading-skeleton">
            <div class="skeleton-spinner">
              <Icon name="spinner" class="animate-spin" />
            </div>
            <p>{{ $t('knowledge.graph.loading3dVisualization') }}</p>
          </div>
        </template>
      </Suspense>
    </div>

    <!-- Entity Details Panel -->
    <transition name="slide">
      <div v-if="selectedEntity" class="details-panel">
        <div class="panel-header">
          <h4>
            <span class="entity-icon" :style="{ background: getNodeColor(selectedEntity.type) }">
              {{ getEntityIcon(selectedEntity.type) }}
            </span>
            {{ selectedEntity.name }}
          </h4>
          <button @click="selectedEntity = null" class="close-btn">
            <Icon name="times" />
          </button>
        </div>

        <div class="panel-content">
          <!-- Entity Info -->
          <div class="info-section">
            <div class="info-row">
              <label>{{ $t('knowledge.graph.typeLabel') }}</label>
              <span class="type-badge" :style="{ background: getNodeColor(selectedEntity.type) }">
                {{ formatTypeName(selectedEntity.type) }}
              </span>
            </div>
            <div class="info-row">
              <label>{{ $t('knowledge.graph.idLabel') }}</label>
              <code>{{ selectedEntity.id }}</code>
            </div>
            <div class="info-row" v-if="selectedEntity.created_at">
              <label>{{ $t('knowledge.graph.createdLabel') }}</label>
              <span>{{ formatDate(selectedEntity.created_at) }}</span>
            </div>
          </div>

          <!-- Observations -->
          <div class="observations-section" v-if="selectedEntity.observations?.length">
            <h5><Icon name="eye" /> {{ $t('knowledge.graph.observations') }}</h5>
            <ul class="observations-list">
              <li v-for="(obs, idx) in selectedEntity.observations" :key="idx">
                {{ obs }}
              </li>
            </ul>
          </div>

          <!-- Relations -->
          <div class="relations-section" v-if="getEntityRelations(selectedEntity.id).length">
            <h5><Icon name="link" /> {{ $t('knowledge.graph.relationsSection') }}</h5>
            <ul class="relations-list">
              <li
                v-for="relation in getEntityRelations(selectedEntity.id)"
                :key="JSON.stringify([relation.from, relation.to, relation.type])"
                @click="navigateToEntity(relation)"
              >
                <span class="relation-type">{{ relation.type }}</span>
                <span class="relation-target">
                  <Icon name="arrow-right" />
                  {{ getEntityName(relation.from === selectedEntity.id ? relation.to : relation.from) }}
                </span>
              </li>
            </ul>
          </div>

          <!-- Actions -->
          <div class="panel-actions">
            <button @click="focusOnEntity(selectedEntity)" class="action-btn">
              <Icon name="crosshairs" />
              {{ $t('knowledge.graph.focus') }}
            </button>
            <button @click="highlightNeighbors(selectedEntity)" class="action-btn">
              <Icon name="expand-arrows-alt" />
              {{ $t('knowledge.graph.neighbors') }}
            </button>
          </div>
        </div>
      </div>
    </transition>

    <!-- Create Entity Modal -->
    <BaseModal
      :model-value="showCreateModal"
      :title="$t('knowledge.graph.createEntityTitle')"
      :close-label="$t('common.close')"
      :width="480"
      @close="showCreateModal = false"
    >
      <template #title>
        <Icon name="plus-circle" /> {{ $t('knowledge.graph.createEntityTitle') }}
      </template>
      <form id="entity-form" @submit.prevent="createEntity" class="entity-form">
          <div class="form-group">
            <label for="entity-name">{{ $t('knowledge.graph.nameLabel') }}</label>
            <input
              id="entity-name"
              v-model="newEntity.name"
              type="text"
              required
              :placeholder="$t('knowledge.graph.namePlaceholder')"
            />
          </div>
          <div class="form-group">
            <label for="entity-type">{{ $t('knowledge.graph.typeRequired') }}</label>
            <select id="entity-type" v-model="newEntity.type" required>
              <option value="">{{ $t('knowledge.graph.selectType') }}</option>
              <option value="conversation">{{ $t('knowledge.graph.typeConversation') }}</option>
              <option value="bug_fix">{{ $t('knowledge.graph.typeBugFix') }}</option>
              <option value="feature">{{ $t('knowledge.graph.typeFeature') }}</option>
              <option value="decision">{{ $t('knowledge.graph.typeDecision') }}</option>
              <option value="task">{{ $t('knowledge.graph.typeTask') }}</option>
              <option value="user_preference">{{ $t('knowledge.graph.typeUserPreference') }}</option>
              <option value="context">{{ $t('knowledge.graph.typeContext') }}</option>
              <option value="learning">{{ $t('knowledge.graph.typeLearning') }}</option>
              <option value="research">{{ $t('knowledge.graph.typeResearch') }}</option>
              <option value="implementation">{{ $t('knowledge.graph.typeImplementation') }}</option>
            </select>
          </div>
          <div class="form-group">
            <label for="entity-observations">{{ $t('knowledge.graph.observationsLabel') }}</label>
            <textarea
              id="entity-observations"
              v-model="newEntity.observations"
              rows="3"
              required
              :placeholder="$t('knowledge.graph.observationsPlaceholder')"
            ></textarea>
          </div>
      </form>

      <template #actions>
        <button type="button" @click="showCreateModal = false" class="action-btn">
          {{ $t('knowledge.graph.cancel') }}
        </button>
        <button type="submit" form="entity-form" class="action-btn primary" :disabled="isCreating">
          <Icon name="spinner" class="animate-spin" v-if="isCreating" />
          <Icon name="plus" v-else />
          {{ $t('knowledge.graph.create') }}
        </button>
      </template>
    </BaseModal>

    <!-- Legend -->
    <div class="graph-legend">
      <h5>{{ $t('knowledge.graph.entityTypesLegend') }}</h5>
      <div class="legend-items">
        <div
          v-for="type in entityTypes"
          :key="type"
          class="legend-item"
          @click="filterByType(type)"
          :class="{ active: selectedType === type }"
        >
          <span class="legend-color" :style="{ background: getNodeColor(type) }"></span>
          <span class="legend-label">{{ formatTypeName(type) }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * KnowledgeGraph - Interactive visualization of memory entities and their relationships
 *
 * @description Provides a Cytoscape.js-powered force-directed graph for visualizing
 * knowledge entities, their types, observations, and inter-entity relationships.
 *
 * @features
 * - Interactive graph visualization with zoom, pan, and node selection
 * - Entity search with debounced input for performance
 * - Filter by entity type with visual legend
 * - Depth control for relationship traversal (1-3 levels)
 * - Entity CRUD operations (create via modal)
 * - Memory orphan cleanup integration (Issue #547)
 * - Responsive layout with grid/force-directed toggle
 *
 * @see Issue #707 - Migrated from custom SVG to Cytoscape.js
 * @see Issue #547 - Memory orphan cleanup integration
 *
 * @author mrveiss
 * @copyright (c) 2025 mrveiss
 */

// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

import Icon from '@/components/ui/Icon.vue'
import { BaseModal, ownValue } from '@autobot/ui'
import { ref, shallowRef, computed, onMounted, onUnmounted, watch, nextTick, defineAsyncComponent } from 'vue'
// Type-only imports — runtime load handled by the shared composable (#5234).
import type cytoscape from 'cytoscape'
import type { Core, NodeSingular } from 'cytoscape'
import { useCytoscapeLibrary } from '@/composables/charts/useCytoscapeLibrary'
import { useI18n } from 'vue-i18n'
import { useKnowledgeGraphEntities } from '@/composables/knowledge/useKnowledgeGraphEntities'
import type { GraphEntity as Entity, GraphRelation as Relation } from '@/composables/knowledge/useKnowledgeGraphEntities'
import { buildGraphElements, patchGraphElements } from '@/composables/knowledge/knowledgeGraphCanvas'
import { useKnowledgeChanges } from '@/composables/knowledge/useKnowledgeChanges'
import { createLogger } from '@/utils/debugUtils'
import { useTransientError } from '@/composables/useTransientError'
import { getCssVar } from '@/composables/useCssVars'
import { useDebouncedFn } from '@/composables/useDebounce'
import MemoryOrphanManager from '@/components/knowledge/MemoryOrphanManager.vue'
import KnowledgeGraphMoreFacts from '@/components/knowledge/KnowledgeGraphMoreFacts.vue'
import { isReducedMotion } from '@/composables/useReducedMotion'
import { createDateFormatter } from '@/utils/formatHelpers'
const KnowledgeGraph3D = defineAsyncComponent(() =>
  import('@/components/knowledge/KnowledgeGraph3D.vue')
)

const logger = createLogger('KnowledgeGraph')

// ============================================================================
// Component Events
// ============================================================================

/**
 * Emitted events from this component
 * @event entity-selected - Fired when user selects an entity node
 * @event graph-refreshed - Fired after graph data is refreshed
 * @event entity-created - Fired when a new entity is created
 */
const emit = defineEmits<{
  /** Emitted when user clicks on an entity node */
  (e: 'entity-selected', entity: Entity | null): void
  /** Emitted after graph data refresh completes */
  (e: 'graph-refreshed', stats: { entities: number; relations: number }): void
  /** Emitted when a new entity is successfully created */
  (e: 'entity-created', entity: Entity): void
}>()

// ============================================================================
// Types
// ============================================================================

// Entity and Relation types are imported from useKnowledgeGraphEntities composable.

interface NewEntity {
  name: string
  type: string
  observations: string
}

// ============================================================================
// State
// ============================================================================

const { t, locale } = useI18n()

const {
  entities,
  relations,
  isLoading, isLoadingMore,
  errorMessage: graphError,
  sources: graphSources,
  fetchGraphData, reloadGraph,
  createGraphEntity, hasMoreFacts, loadMoreFacts,
} = useKnowledgeGraphEntities()

// #23560: a change to knowledge this user may read is drawn into the open graph.
useKnowledgeChanges(async (namedFacts, linkChanges) => {
  await reloadGraph(namedFacts, linkChanges)
  await patchCanvas()
})

/**
 * #17612: an empty canvas had one explanation on screen -- "No Entities Found",
 * with an invitation to create one -- and three possible causes. A store that
 * could not be read produced the same words as a store that was read and holds
 * nothing, because the only question asked was `entities.length === 0`. The
 * failure notification is a `useTransientError(5000)` toast, so after five
 * seconds the false version was all that remained.
 */
const failedSources = computed(() => graphSources.value.filter((source) => !source.ok))

/** Some stores answered and some did not: what is drawn is a partial graph. */
const graphIsPartial = computed(
  () => failedSources.value.length > 0 && failedSources.value.length < graphSources.value.length,
)

/** Read, and genuinely holding nothing. The only case that may invite a create. */
const graphIsEmpty = computed(
  () => graphSources.value.length > 0 && failedSources.value.length === 0 && entities.value.length === 0,
)

/** A store's name for the reader; `key` is a wire value, not a label. */
function sourceLabel(key: string): string {
  return t(`knowledge.graph.source.${key}`)
}

const { message: errorMessage, show: showError, clear: clearError } = useTransientError(5000)
watch(graphError, (msg) => {
  if (msg) showError(msg)
  else clearError()
})

const isCreating = ref(false)
const selectedEntity = ref<Entity | null>(null)
const searchQuery = ref('')
const selectedType = ref('')
const graphDepth = ref(2)
const layoutMode = ref<'force' | 'grid'>('force')
const showCreateModal = ref(false)
const showCleanupPanel = ref(false)
const zoomLevel = ref(1)
const isFullscreen = ref(false)
const viewMode = ref<'2d' | '3d'>('2d')

// New entity form
const newEntity = ref<NewEntity>({
  name: '',
  type: '',
  observations: ''
})

// Cytoscape instance - using shallowRef for non-reactive external library instance
const cytoscapeContainer = ref<HTMLElement | null>(null)
const cy = shallowRef<Core | null>(null)

// Cytoscape lazy-load state is owned by the shared composable (#5234).
// The `onReady` callback performs 2D init once the library is available.
// Previously this file eagerly `import cytoscape + fcose` at module load,
// adding the entire cytoscape bundle to whichever chunk this component
// landed in. Now code-split like FunctionCallGraph/ImportTreeChart.
const {
  loading: cytoscapeLoading,
  error: cytoscapeError,
  cytoscapeModule,
  ensureReady: ensureCytoscapeReady,
  retry: retryCytoscape,
} = useCytoscapeLibrary(() => {
  if (viewMode.value === '2d' && !cy.value && cytoscapeContainer.value) {
    initCytoscape()
    updateCytoscapeElements()
  }
})

// ============================================================================
// Utilities
// ============================================================================

/** Debounced graph update for search performance (300ms delay, auto-cleanup on unmount) */
const { debouncedFn: debouncedUpdateGraph } = useDebouncedFn(() => {
  updateCytoscapeElements()
}, 300)

// ============================================================================
// Computed
// ============================================================================

const entityTypes = computed(() => {
  const types = new Set(entities.value.map(e => e.type))
  return Array.from(types).sort()
})

const filteredEntities = computed(() => {
  let result = entities.value

  if (searchQuery.value) {
    const query = searchQuery.value.toLowerCase()
    result = result.filter(e =>
      e.name.toLowerCase().includes(query) ||
      e.type.toLowerCase().includes(query) ||
      e.observations.some(o => o.toLowerCase().includes(query))
    )
  }

  if (selectedType.value) {
    result = result.filter(e => e.type === selectedType.value)
  }

  return result
})

const graphEdges = computed(() => {
  const entityIds = new Set(filteredEntities.value.map(e => e.id))
  return relations.value.filter(r =>
    entityIds.has(r.from) && entityIds.has(r.to)
  )
})

const relationCount = computed(() => graphEdges.value.length)

// ============================================================================
// Node Colors & Icons
// ============================================================================

/**
 * Returns the color associated with an entity type for graph visualization
 * Issue #704: Uses CSS design tokens for theming support
 * @param type - The entity type (e.g., 'conversation', 'bug_fix')
 * @returns Hex color code for the entity type, defaults to gray
 */
function getNodeColor(type: string): string {
  // Issue #704: Map entity types to design token colors
  const colorMap: Record<string, string> = {
    // Knowledge Base types
    category: getCssVar('--color-primary', '#6366f1'),
    fact: getCssVar('--color-success', '#10b981'),
    // Memory entity types - using chart colors for variety
    conversation: getCssVar('--chart-blue', '#3b82f6'),
    bug_fix: getCssVar('--color-error', '#ef4444'),
    feature: getCssVar('--chart-green', '#22c55e'),
    decision: getCssVar('--color-warning', '#f59e0b'),
    task: getCssVar('--chart-purple', '#8b5cf6'),
    user_preference: getCssVar('--chart-pink', '#ec4899'),
    context: getCssVar('--color-primary', '#6366f1'),
    learning: getCssVar('--chart-teal', '#14b8a6'),
    research: getCssVar('--chart-orange', '#f97316'),
    implementation: getCssVar('--chart-cyan', '#06b6d4'),
    chat_session: getCssVar('--chart-blue', '#3b82f6')
  }
  return ownValue(colorMap, type, '') || getCssVar('--text-tertiary', '#6b7280')
}

/**
 * Returns the emoji icon associated with an entity type
 * @param type - The entity type
 * @returns Emoji icon for the entity type, defaults to document icon
 */
function getEntityIcon(type: string): string {
  const icons: Record<string, string> = {
    // Knowledge Base types
    category: '📁',
    fact: '💡',
    // Memory entity types
    conversation: '💬',
    bug_fix: '🐛',
    feature: '✨',
    decision: '⚖️',
    task: '📋',
    user_preference: '👤',
    context: '📌',
    learning: '📚',
    research: '🔬',
    implementation: '💻',
    chat_session: '💬'
  }
  return ownValue(icons, type, '📄')
}

/**
 * Formats a snake_case type name to Title Case for display
 * @param type - The snake_case type name
 * @returns Formatted type name (e.g., 'bug_fix' -> 'Bug Fix')
 */
function formatTypeName(type: string): string {
  return type
    .split('_')
    .map(word => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}

/**
 * Formats a Unix timestamp to a human-readable date string
 * @param timestamp - Unix timestamp in seconds
 * @returns Formatted date string (e.g., 'Jan 7, 2026')
 */
const formatDate = createDateFormatter({ kind: 'date', locale: () => locale.value, unit: 'seconds', intl: { year: 'numeric', month: 'short', day: 'numeric' } })

// ============================================================================
// Cytoscape Initialization
// ============================================================================

/**
 * Initializes the Cytoscape.js graph instance
 * Sets up event handlers for node selection, hover effects, and zoom tracking
 */
function initCytoscape(): void {
  if (!cytoscapeModule.value || !cytoscapeContainer.value) return

  cy.value = cytoscapeModule.value({
    container: cytoscapeContainer.value,
    style: getCytoscapeStyles(),
    elements: [],
    minZoom: 0.2,
    maxZoom: 3,
    wheelSensitivity: 0.3,
    boxSelectionEnabled: false
  })

  const cyInstance = cy.value

  // Event handlers
  cyInstance.on('tap', 'node', (evt: cytoscape.EventObject) => {
    const node = evt.target as NodeSingular
    const entityId = node.id()
    const entity = entities.value.find(e => e.id === entityId)
    if (entity) {
      selectedEntity.value = entity
      emit('entity-selected', entity)
    }
  })

  cyInstance.on('tap', (evt: cytoscape.EventObject) => {
    if (evt.target === cyInstance) {
      selectedEntity.value = null
      emit('entity-selected', null)
      clearHighlight()
    }
  })

  cyInstance.on('mouseover', 'node', (evt: cytoscape.EventObject) => {
    const node = evt.target as NodeSingular
    highlightConnectedNodes(node)
  })

  cyInstance.on('mouseout', 'node', () => {
    clearHighlight()
  })

  cyInstance.on('zoom', () => {
    zoomLevel.value = cy.value?.zoom() || 1
  })

  logger.debug('Cytoscape initialized')
}

/**
 * Returns Cytoscape graph styles using design tokens
 * Issue #704: All colors now use CSS custom properties for theming
 */
function getCytoscapeStyles(): cytoscape.StylesheetStyle[] {
  // Issue #704: Read colors from design tokens at style creation time
  const textPrimary = getCssVar('--text-primary', '#e2e8f0')
  const bgSecondary = getCssVar('--bg-secondary', '#1e293b')
  const bgTertiary = getCssVar('--bg-tertiary', '#334155')
  const textSecondary = getCssVar('--text-secondary', '#94a3b8')
  const borderDefault = getCssVar('--border-default', '#64748b')
  const colorWarning = getCssVar('--color-warning', '#fbbf24')

  return [
    {
      selector: 'node',
      style: {
        'background-color': 'data(color)',
        'label': 'data(label)',
        'width': 'data(size)',
        'height': 'data(size)',
        'font-size': '11px',
        'text-valign': 'bottom',
        'text-halign': 'center',
        'text-margin-y': 8,
        'color': textPrimary,
        'text-outline-color': bgSecondary,
        'text-outline-width': 2,
        'border-width': 2,
        'border-color': bgTertiary,
        'text-max-width': '100px',
        'text-wrap': 'ellipsis'
      }
    },
    {
      selector: 'node:selected',
      style: {
        'border-width': 4,
        'border-color': '#ffffff'
      }
    },
    {
      selector: 'node.highlighted',
      style: {
        'border-width': 3,
        'border-color': colorWarning
      }
    },
    {
      selector: 'node.dimmed',
      style: {
        'opacity': 0.15
      }
    },
    {
      selector: 'edge',
      style: {
        'width': 2,
        'line-color': borderDefault,
        'target-arrow-color': borderDefault,
        'target-arrow-shape': 'triangle',
        'curve-style': 'bezier',
        'label': 'data(label)',
        'font-size': '9px',
        'text-rotation': 'autorotate',
        'text-margin-y': -10,
        'color': textSecondary,
        'text-outline-color': bgSecondary,
        'text-outline-width': 1,
        'opacity': 0.6
      }
    },
    {
      selector: 'edge.highlighted',
      style: {
        'line-color': colorWarning,
        'target-arrow-color': colorWarning,
        'width': 3,
        'opacity': 1
      }
    },
    {
      selector: 'edge.dimmed',
      style: {
        'opacity': 0.1
      }
    }
  ]
}

// ============================================================================
// Graph Data Management
// ============================================================================

/**
 * Updates Cytoscape graph elements based on filtered entities and relations
 * Rebuilds nodes and edges, then runs the layout algorithm
 */
function updateCytoscapeElements(): void {
  if (viewMode.value !== '2d' || !cy.value) return

  const elements = buildGraphElements(filteredEntities.value, graphEdges.value, getNodeColor)

  // Update graph
  cy.value.elements().remove()
  cy.value.add(elements)

  // Run layout
  runLayout()
}

/** A canvas drawn into a container that has since left the page is dropped, so the next draw makes a new one. */
function dropDetachedCanvas(): void {
  const host = cy.value?.container?.()
  if (cy.value && host && host !== cytoscapeContainer.value) {
    cy.value.destroy()
    cy.value = null
  }
}

/** Draws a reloaded graph into the open canvas: selection, zoom and node positions stay (#23560). */
async function patchCanvas(): Promise<void> {
  const selectedId = selectedEntity.value?.id
  if (selectedId) {
    selectedEntity.value = entities.value.find(e => e.id === selectedId) ?? null
    if (!selectedEntity.value) emit('entity-selected', null)
  }
  await nextTick()
  dropDetachedCanvas()
  if (viewMode.value !== '2d' || !cytoscapeContainer.value) return
  if (!cy.value) await ensureCytoscapeReady()
  else patchGraphElements(cy.value, buildGraphElements(filteredEntities.value, graphEdges.value, getNodeColor))
}

/**
 * Runs the graph layout algorithm (force-directed or grid)
 * Uses fcose for force-directed layout with customized physics settings
 */
function runLayout(): void {
  if (!cy.value) return

  const layoutOptions = layoutMode.value === 'force'
    ? {
        name: 'fcose',
        // #14770: see FunctionCallGraph — the layout still runs, it just does
        // not animate its way there.
        animate: !isReducedMotion(),
        animationDuration: 500,
        fit: true,
        padding: 50,
        nodeDimensionsIncludeLabels: true,
        idealEdgeLength: 150,
        nodeRepulsion: 8000,
        gravity: 0.25,
        gravityRange: 1.5
      }
    : {
        name: 'grid',
        animate: !isReducedMotion(),
        animationDuration: 300,
        fit: true,
        padding: 50,
        avoidOverlap: true,
        nodeDimensionsIncludeLabels: true
      }

  cy.value.layout(layoutOptions as cytoscape.LayoutOptions).run()
}

// ============================================================================
// Data Fetching
// ============================================================================

/**
 * Handles cleanup completion from MemoryOrphanManager
 * Hides the cleanup panel and refreshes the graph
 */
function handleCleanupComplete(): void {
  showCleanupPanel.value = false
  refreshGraph()
}

/**
 * Refreshes the knowledge graph by delegating to useKnowledgeGraphEntities.fetchGraphData().
 * Emits 'graph-refreshed' event on successful load with entity/relation counts.
 */
async function refreshGraph(): Promise<void> {
  await fetchGraphData()

  // Wait for DOM to render the graph container (it's conditionally rendered)
  await nextTick()
  dropDetachedCanvas() // the spinner replaced the container the canvas was drawn in

  // Initialize Cytoscape if not already done (2D mode only, container now exists).
  // #5234: delegates to useCytoscapeLibrary so the library is lazy-loaded
  // and the onReady callback runs init + updateCytoscapeElements. If the
  // container isn't mounted yet (3D mode), ensureReady is a no-op init.
  if (viewMode.value === '2d' && !cy.value && cytoscapeContainer.value) {
    await ensureCytoscapeReady()
  } else {
    updateCytoscapeElements()
  }

  // Emit refresh event with statistics
  emit('graph-refreshed', {
    entities: entities.value.length,
    relations: relations.value.length
  })
}

/**
 * Creates a new entity via the composable, updates the graph, and emits events.
 * Validates required fields before delegating to useKnowledgeGraphEntities.createGraphEntity().
 */
async function createEntity(): Promise<void> {
  if (!newEntity.value.name || !newEntity.value.type || !newEntity.value.observations) {
    showError('Please fill in all required fields')
    return
  }

  isCreating.value = true
  clearError()

  try {
    const created = await createGraphEntity(newEntity.value)

    updateCytoscapeElements()

    if (created) {
      emit('entity-created', created)
    }

    showCreateModal.value = false
    newEntity.value = { name: '', type: '', observations: '' }
  } catch (error) {
    logger.error('Failed to create entity:', error)
    showError(error instanceof Error ? error.message : 'Failed to create entity')
  } finally {
    isCreating.value = false
  }
}

// ============================================================================
// Interactions
// ============================================================================

/**
 * Highlights a node and its connected neighbors, dimming all other elements
 * @param node - The Cytoscape node to highlight
 */
function highlightConnectedNodes(node: NodeSingular): void {
  if (!cy.value) return

  const neighborhood = node.neighborhood().add(node)
  cy.value.elements().addClass('dimmed')
  neighborhood.removeClass('dimmed').addClass('highlighted')
}

/**
 * Highlights an entity's neighbors in the graph
 * @param entity - The entity whose neighbors to highlight
 */
function highlightNeighbors(entity: Entity): void {
  if (!cy.value) return

  const node = cy.value.getElementById(entity.id)
  if (node.length) {
    highlightConnectedNodes(node as NodeSingular)
  }
}

/**
 * Clears all highlight effects from the graph
 */
function clearHighlight(): void {
  if (!cy.value) return
  cy.value.elements().removeClass('dimmed').removeClass('highlighted')
}

/**
 * Centers and zooms the graph on a specific entity
 * @param entity - The entity to focus on
 */
function focusOnEntity(entity: Entity): void {
  if (!cy.value) return

  const node = cy.value.getElementById(entity.id)
  if (node.length) {
    // #14770: the viewport still ends up centred on the node either way —
    // a zero duration jumps there instead of gliding.
    cy.value.animate({
      center: { eles: node },
      zoom: 1.5
    }, {
      duration: isReducedMotion() ? 0 : 300
    })
  }
}

/**
 * Gets all relations involving a specific entity
 * @param entityId - The entity ID to find relations for
 * @returns Array of relations where the entity is either source or target
 */
function getEntityRelations(entityId: string): Relation[] {
  return relations.value.filter(r => r.from === entityId || r.to === entityId)
}

/**
 * Gets the display name for an entity by ID
 * @param entityId - The entity ID to look up
 * @returns Entity name or the ID if entity not found
 */
function getEntityName(entityId: string): string {
  const entity = entities.value.find(e => e.id === entityId)
  return entity?.name || entityId
}

/**
 * Navigates to the other entity in a relation and focuses on it
 * @param relation - The relation to navigate through
 */
function navigateToEntity(relation: Relation): void {
  const targetId = relation.from === selectedEntity.value?.id ? relation.to : relation.from
  const target = entities.value.find(e => e.id === targetId)
  if (target) {
    selectedEntity.value = target
    emit('entity-selected', target)
    focusOnEntity(target)
  }
}

// ============================================================================
// Controls
// ============================================================================

/**
 * Handles search input with debouncing for performance
 * Uses 300ms delay to avoid excessive graph updates during typing
 */
function handleSearch(): void {
  debouncedUpdateGraph()
}

/**
 * Clears the search query and updates the graph immediately
 */
function clearSearch(): void {
  searchQuery.value = ''
  updateCytoscapeElements()
}

/**
 * Filters entities by type and updates the graph
 */
function filterEntities(): void {
  updateCytoscapeElements()
}

/**
 * Toggles type filter - selecting same type again clears the filter
 * @param type - The entity type to filter by
 */
function filterByType(type: string): void {
  selectedType.value = selectedType.value === type ? '' : type
  updateCytoscapeElements()
}

/**
 * Toggles between force-directed and grid layout modes (2D only)
 */
function toggleLayout(): void {
  layoutMode.value = layoutMode.value === 'force' ? 'grid' : 'force'
  runLayout()
}

/**
 * Toggles between 2D (Cytoscape) and 3D (Three.js) render modes
 * Issue #3330: 3D force-graph view toggle
 */
function toggleViewMode(): void {
  if (viewMode.value === '2d') {
    // Destroy Cytoscape to stop its RAF loop before switching to 3D (Issue #3363)
    if (cy.value) {
      cy.value.destroy()
      cy.value = null
    }
    viewMode.value = '3d'
  } else {
    viewMode.value = '2d'
    // Double nextTick: first tick commits the v-if DOM change; second tick guarantees
    // the container has non-zero dimensions before Cytoscape initialises (Issue #3400)
    nextTick(() => {
      nextTick(async () => {
        if (!cy.value && cytoscapeContainer.value) {
          // #5234: ensureCytoscapeReady lazy-loads the library then fires
          // the onReady callback which does init + updateCytoscapeElements.
          await ensureCytoscapeReady()
        } else {
          updateCytoscapeElements()
        }
      })
    })
  }
}

/**
 * Zooms the graph in by 25%
 */
function zoomIn(): void {
  if (!cy.value) return
  cy.value.zoom(cy.value.zoom() * 1.25)
  cy.value.center()
}

/**
 * Zooms the graph out by 20%
 */
function zoomOut(): void {
  if (!cy.value) return
  cy.value.zoom(cy.value.zoom() * 0.8)
  cy.value.center()
}

/**
 * Fits the entire graph within the viewport with 50px padding
 */
function fitGraph(): void {
  if (!cy.value) return
  cy.value.fit(undefined, 50)
  zoomLevel.value = cy.value.zoom()
}

/**
 * Toggles fullscreen mode for the graph visualization
 */
function toggleFullscreen(): void {
  isFullscreen.value = !isFullscreen.value
  // Re-fit the graph after transition
  nextTick(() => {
    setTimeout(() => {
      if (cy.value) {
        cy.value.resize()
        fitGraph()
      }
    }, 100)
  })
}

// ============================================================================
// Lifecycle
// ============================================================================

onMounted(() => {
  // Don't init Cytoscape here - container may not exist yet (conditionally rendered)
  // It will be initialized in refreshGraph() after data loads
  refreshGraph()
})

onUnmounted(() => {
  if (cy.value) {
    cy.value.destroy()
    cy.value = null
  }
})

watch(layoutMode, () => {
  runLayout()
})
</script>

<style scoped>
/**
 * Issue #704: CSS Design System - Using design tokens
 * All colors reference CSS custom properties from design-tokens.css
 */
.knowledge-graph {
  padding: var(--spacing-lg);
  height: 100%;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-md);
  background: var(--bg-primary);
}

/* Header */
.graph-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-bottom: var(--spacing-md);
  border-bottom: 1px solid var(--border-subtle);
}

.header-content h3 {
  font-size: var(--text-xl);
  font-weight: var(--font-bold);
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
}

.header-content h3 .icon {
  color: var(--color-primary);
}

.header-description {
  color: var(--text-secondary);
  font-size: var(--text-sm);
  margin-top: var(--spacing-xs);
}

.header-actions {
  display: flex;
  gap: var(--spacing-sm);
}

/* Action Buttons */
.action-btn {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  padding: var(--spacing-sm) var(--spacing-md);
  border: 1px solid var(--border-default);
  background: var(--bg-card);
  border-radius: var(--radius-md);
  font-size: var(--text-sm);
  font-weight: var(--font-medium);
  color: var(--text-primary);
  cursor: pointer;
  transition: all var(--duration-200);
}

.action-btn:hover:not(:disabled) {
  background: var(--bg-hover);
  border-color: var(--border-strong);
}

.action-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.action-btn.primary {
  background: var(--color-primary);
  color: var(--text-on-primary);
  border-color: transparent;
}

.action-btn.primary:hover:not(:disabled) {
  box-shadow: var(--shadow-primary);
}

.action-btn.refresh {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.action-btn.view-mode-btn {
  border-color: var(--chart-purple);
  color: var(--chart-purple);
}

.action-btn.view-mode-btn:hover:not(:disabled) {
  background: color-mix(in srgb, var(--chart-purple) 15%, transparent);
}

.action-btn.view-mode-btn.active {
  background: var(--chart-purple);
  color: white;
}

.action-btn.cleanup {
  border-color: var(--color-warning);
  color: var(--warn-fg);
}

.action-btn.cleanup:hover:not(:disabled) {
  background: var(--color-warning-bg);
}

.action-btn.cleanup.active {
  background: var(--color-warning);
  color: white;
}

/* Cleanup Panel */
.cleanup-panel-wrapper {
  margin-bottom: var(--spacing-md);
}

/* Slide down transition */
.slide-down-enter-active,
.slide-down-leave-active {
  transition: all var(--duration-300) var(--ease-out);
  overflow: hidden;
}

.slide-down-enter-from,
.slide-down-leave-to {
  opacity: 0;
  transform: translateY(-10px);
  max-height: 0;
}

.slide-down-enter-to,
.slide-down-leave-from {
  opacity: 1;
  transform: translateY(0);
  max-height: 1000px;
}

/* Error Notification */
.error-notification {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  padding: var(--spacing-sm) var(--spacing-md);
  background: var(--color-error-bg);
  border: 1px solid var(--color-error-border);
  border-left: 4px solid var(--color-error);
  border-radius: var(--radius-md);
  color: var(--alert-text);
}

.error-notification i.fa-exclamation-circle {
  color: var(--alert-text);
}

.error-notification span {
  flex: 1;
  font-size: var(--text-sm);
}

.close-btn {
  background: none;
  border: none;
  padding: var(--spacing-xs);
  cursor: pointer;
  color: var(--text-secondary);
  opacity: 0.7;
  transition: opacity var(--duration-200);
}

.close-btn:hover {
  opacity: 1;
}

/* Controls */
.graph-controls {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-md);
  align-items: center;
  padding: var(--spacing-md);
  background: var(--bg-secondary);
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-subtle);
}

.control-group {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
}

.control-group label {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  font-weight: var(--font-medium);
}

.search-group {
  flex: 1;
  min-width: 200px;
  max-width: 300px;
  position: relative;
  background: var(--bg-input);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  padding: var(--spacing-sm) var(--spacing-sm);
}

.search-group input {
  flex: 1;
  border: none;
  outline: none;
  font-size: var(--text-sm);
  width: 100%;
  background: transparent;
  color: var(--text-primary);
}
.search-group input:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.search-group input::placeholder {
  color: var(--text-tertiary);
}

.search-group .clear-btn {
  position: absolute;
  right: var(--spacing-sm);
  top: 50%;
  transform: translateY(-50%);
  font-size: var(--text-xs);
  color: var(--text-tertiary);
}

.control-group select {
  padding: var(--spacing-xs) var(--spacing-sm);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  font-size: var(--text-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  cursor: pointer;
}

.stats-summary {
  margin-left: auto;
  display: flex;
  gap: var(--spacing-md);
}

.stats-summary .stat {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.node-icon {
  color: var(--color-primary);
}

.edge-icon {
  color: var(--text-tertiary);
}

/* Loading State */
.loading-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-md);
  color: var(--text-secondary);
}

.loading-state .spinner {
  font-size: 2rem;
  color: var(--color-primary);
}

/* #17612: the unreadable-store variant of the empty state, and the banner a
   partial graph keeps. Every token below was checked to be defined before it
   was used -- #17552: a var() naming nothing does not fall back to the intended
   colour, it renders transparent or inherits. `--color-warning-text` and
   `--color-text-secondary` are the plausible names, and neither exists; the
   real ones are `--text-on-warning` and `--text-secondary`. */
/* Empty State */
.empty-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-md);
  padding: var(--spacing-xl);
  text-align: center;
}

.empty-icon {
  width: var(--spacing-20);
  height: var(--spacing-20);
  border-radius: 50%;
  background: var(--color-primary-bg);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 2rem;
  color: var(--color-primary);
}

.empty-state h4 {
  font-size: var(--text-lg);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
}

.empty-state p {
  color: var(--text-secondary);
  font-size: var(--text-sm);
}

/* Graph Container */
.graph-container {
  flex: 1;
  position: relative;
  background: var(--bg-tertiary);
  border-radius: var(--radius-lg);
  overflow: hidden;
  min-height: 500px;
  border: 1px solid var(--border-subtle);
}

.cytoscape-container {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  min-height: 400px;
}

/* #5234: lazy-load states for the cytoscape library */
.cytoscape-loading {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-sm);
  color: var(--text-secondary);
  z-index: 2;
}

.chart-error {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-sm);
  color: var(--text-secondary);
  z-index: 2;
}

.loading-spinner {
  width: var(--spacing-8);
  height: var(--spacing-8);
  border: 3px solid var(--border-default, var(--border-subtle));
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: spin 0.6s linear infinite;
}

.error-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--spacing-10);
  height: var(--spacing-10);
  background: var(--color-error-bg);
  color: var(--alert-text);
  border-radius: 50%;
  font-weight: bold;
  font-size: var(--text-xl);
}

.btn-link {
  background: none;
  border: none;
  color: var(--color-primary);
  cursor: pointer;
  text-decoration: underline;
  font-size: var(--text-sm);
  padding: var(--spacing-0);
}

/* Zoom Controls */
.zoom-controls {
  position: absolute;
  bottom: var(--spacing-md);
  right: var(--spacing-md);
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  background: var(--bg-card);
  padding: var(--spacing-sm);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-md);
  border: 1px solid var(--border-subtle);
}

.zoom-controls button {
  width: var(--spacing-8);
  height: var(--spacing-8);
  border: 1px solid var(--border-default);
  background: var(--bg-input);
  border-radius: var(--radius-sm);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-secondary);
  transition: all var(--duration-200);
}

.zoom-controls button:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.zoom-level {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  min-width: var(--spacing-10);
  text-align: center;
}

/* Details Panel */
.details-panel {
  position: absolute;
  top: var(--spacing-md);
  right: var(--spacing-md);
  width: 320px;
  max-height: calc(100% - 2rem);
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-xl);
  overflow: hidden;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-subtle);
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-md);
  background: var(--color-primary);
  color: var(--text-on-primary);
}

.panel-header h4 {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  font-size: var(--text-base);
  font-weight: var(--font-semibold);
}

.entity-icon {
  width: var(--spacing-7);
  height: var(--spacing-7);
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--text-sm);
}

.panel-header .close-btn {
  color: var(--text-on-primary);
}

.panel-content {
  padding: var(--spacing-md);
  overflow-y: auto;
  flex: 1;
}

.info-section {
  margin-bottom: var(--spacing-md);
}

.info-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-sm) 0;
  border-bottom: 1px solid var(--border-subtle);
}

.info-row label {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  font-weight: var(--font-medium);
}

.info-row code {
  font-size: var(--text-xs);
  background: var(--bg-secondary);
  padding: var(--spacing-xs) var(--spacing-sm);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
}

.type-badge {
  font-size: var(--text-xs);
  color: white;
  padding: var(--spacing-xs) var(--spacing-sm);
  border-radius: var(--radius-sm);
}

.observations-section,
.relations-section {
  margin-bottom: var(--spacing-md);
}

.observations-section h5,
.relations-section h5 {
  font-size: var(--text-sm);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin-bottom: var(--spacing-sm);
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
}

.observations-list {
  list-style: none;
  padding: var(--spacing-0);
  margin: var(--spacing-0);
}

.observations-list li {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  padding: var(--spacing-sm);
  background: var(--bg-secondary);
  border-radius: var(--radius-sm);
  margin-bottom: var(--spacing-sm);
}

.relations-list {
  list-style: none;
  padding: var(--spacing-0);
  margin: var(--spacing-0);
}

.relations-list li {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  font-size: var(--text-sm);
  padding: var(--spacing-sm);
  background: var(--bg-secondary);
  border-radius: var(--radius-sm);
  margin-bottom: var(--spacing-sm);
  cursor: pointer;
  transition: background var(--duration-200);
}

.relations-list li:hover {
  background: var(--bg-hover);
}

.relation-type {
  background: var(--color-primary-bg);
  color: var(--color-primary);
  padding: 2px var(--spacing-sm);
  border-radius: var(--radius-sm);
  font-size: var(--text-xs);
  font-weight: var(--font-medium);
}

.relation-target {
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: var(--spacing-xs);
}

.relation-target .icon {
  width: var(--text-xs); height: var(--text-xs);
  color: var(--text-tertiary);
}

.panel-actions {
  display: flex;
  gap: var(--spacing-sm);
  padding-top: var(--spacing-md);
  border-top: 1px solid var(--border-subtle);
}

.panel-actions .action-btn {
  flex: 1;
  justify-content: center;
  font-size: var(--text-sm);
}

/* Modal */
/* #10882: overlay/header/footer chrome now provided by @autobot/ui BaseModal. */

.form-group {
  margin-bottom: var(--spacing-md);
}

.form-group label {
  display: block;
  font-size: var(--text-sm);
  font-weight: var(--font-medium);
  color: var(--text-primary);
  margin-bottom: var(--spacing-xs);
}

.form-group input,
.form-group select,
.form-group textarea {
  width: 100%;
  padding: var(--spacing-sm) var(--spacing-sm);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  font-size: var(--text-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  transition: border-color var(--duration-200);
}

.form-group input:focus,
.form-group select:focus,
.form-group textarea:focus {
  outline: none;
  border-color: var(--color-primary);
  box-shadow: var(--shadow-focus);
}
.form-group input:focus-visible,
.form-group select:focus-visible,
.form-group textarea:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}
/* Legend */
.graph-legend {
  padding: var(--spacing-md);
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  border: 1px solid var(--border-subtle);
}

.graph-legend h5 {
  font-size: var(--text-sm);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin-bottom: var(--spacing-sm);
}

.legend-items {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-sm);
}

.legend-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-xs);
  padding: var(--spacing-xs) var(--spacing-sm);
  background: var(--bg-secondary);
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
  cursor: pointer;
  transition: all var(--duration-200);
  border: 1px solid transparent;
}

.legend-item:hover {
  background: var(--bg-hover);
}

.legend-item.active {
  background: var(--color-primary-bg);
  border-color: var(--color-primary);
}

.legend-color {
  width: var(--spacing-3);
  height: var(--spacing-3);
  border-radius: 50%;
}

.legend-label {
  color: var(--text-primary);
}

/* Transitions */
.slide-enter-active,
.slide-leave-active {
  transition: all var(--duration-300) var(--ease-out);
}

.slide-enter-from,
.slide-leave-to {
  opacity: 0;
  transform: translateX(20px);
}

/* Responsive */
@media (max-width: 768px) {
  .graph-header {
    flex-direction: column;
    gap: var(--spacing-md);
    align-items: flex-start;
  }

  .graph-controls {
    flex-direction: column;
    align-items: stretch;
  }

  .search-group {
    max-width: none;
  }

  .stats-summary {
    margin-left: var(--spacing-0);
    justify-content: center;
  }

  .details-panel {
    width: 100%;
    max-width: none;
    top: auto;
    bottom: 0;
    right: 0;
    left: 0;
    border-radius: var(--radius-lg) var(--radius-lg) 0 0;
    max-height: 50%;
  }
}

/* Fullscreen mode */
.knowledge-graph.fullscreen {
  position: fixed !important;
  top: 0 !important;
  left: 0 !important;
  right: 0 !important;
  bottom: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  z-index: var(--z-maximum) !important;
  border-radius: 0 !important;
  margin: 0 !important;
  background: var(--bg-primary);
}

.knowledge-graph.fullscreen .graph-container {
  flex: 1;
  min-height: calc(100vh - 250px);
}

.knowledge-graph.fullscreen .cytoscape-container {
  min-height: calc(100vh - 300px);
}

.control-separator {
  color: var(--border-default);
  font-size: var(--text-sm);
  margin: var(--spacing-0) var(--spacing-1);
}

/* 3D Graph Loading Skeleton */
.graph3d-loading-skeleton {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  min-height: 500px;
  gap: var(--spacing-md);
  color: var(--text-tertiary);
}

.skeleton-spinner {
  font-size: 2.5rem;
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

</style>
