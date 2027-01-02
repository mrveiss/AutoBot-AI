<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  KBSearchResultPanel — Issue #3296; Refined UI port in #18244.
  Ranked KB full-text search results: title, relevance score and a highlighted snippet per hit,
  keyboard navigation (arrows, Enter, Escape), and the selected hit's document beside the list
  (KBSearchDocViewer). Query terms are highlighted in snippets and in the full text.
-->
<template>
  <div
    ref="panelRef"
    class="kb-search-result-panel"
    role="region"
    :aria-label="$t('knowledge.searchPanel.label')"
    tabindex="-1"
    @keydown="handleKeydown"
  >
    <header class="panel-header">
      <div class="panel-title">
        <Icon name="search" aria-hidden="true" />
        <span v-if="loading">{{ $t('knowledge.searchPanel.searching') }}</span>
        <span v-else-if="results.length">
          {{ $t('knowledge.searchPanel.resultsFor', { count: results.length }) }}
          <em class="query-label">"{{ query }}"</em>
        </span>
        <span v-else>{{ $t('knowledge.searchPanel.noResultsFor') }} <em class="query-label">"{{ query }}"</em></span>
      </div>
      <BaseButton variant="ghost" size="sm" :aria-label="$t('knowledge.searchPanel.close')" @click="emit('close')">
        <Icon name="times" aria-hidden="true" />
      </BaseButton>
    </header>

    <div v-if="loading" class="result-list" aria-busy="true">
      <BaseSkeleton v-for="n in 3" :key="n" :lines="3" />
    </div>

    <div v-else-if="results.length" class="panel-body">
      <ul ref="listRef" class="result-list" role="listbox" :aria-label="$t('knowledge.searchPanel.rankedLabel')">
        <li
          v-for="(result, index) in results"
          :key="result.document?.id || `r-${index}`"
          :class="['result-item', { selected: selectedIndex === index }]"
          role="option"
          :aria-selected="selectedIndex === index"
          :tabindex="selectedIndex === index ? 0 : -1"
          @click="selectResult(index)"
          @keydown.enter.prevent="openSelected"
        >
          <div class="result-item-header">
            <span class="result-rank">{{ index + 1 }}</span>
            <span class="result-title">{{ titleOf(result) }}</span>
            <BaseTooltip :text="$t('knowledge.searchPanel.relevance', { score: percent(result.score) })" placement="left">
              <template #default="{ describedby }">
                <BaseBadge :variant="scoreVariant(result.score)" size="xs" tabindex="0" :aria-describedby="describedby">
                  {{ percent(result.score) }}%
                </BaseBadge>
              </template>
            </BaseTooltip>
            <BaseTooltip v-if="result.rerank_score != null" :text="$t('knowledge.searchPanel.rerank', { score: percent(result.rerank_score) })" placement="left">
              <template #default="{ describedby }">
                <BaseBadge variant="info" size="xs" tabindex="0" :aria-describedby="describedby">
                  <Icon name="brain" aria-hidden="true" /> {{ percent(result.rerank_score) }}%
                </BaseBadge>
              </template>
            </BaseTooltip>
          </div>
          <div class="result-item-meta">
            <span><Icon name="folder" aria-hidden="true" /> {{ result.document?.category || $t('knowledge.searchPanel.general') }}</span>
            <span><Icon name="file-alt" aria-hidden="true" /> {{ result.document?.type || $t('knowledge.searchPanel.text') }}</span>
          </div>
          <div v-if="alsoInOf(result)" class="result-item-meta" data-testid="result-also-in">
            <span>{{ $t('knowledge.searchPanel.alsoIn', { titles: alsoInOf(result) }) }}</span>
          </div>
          <p class="result-snippet" v-html="snippetOf(result)"></p>
        </li>
      </ul>

      <!-- One grid cell for the viewer column, so the load-failure notice never displaces the viewer. -->
      <div class="flex min-h-0 min-w-0 flex-col gap-2" data-testid="viewer-column">
        <BaseAlert
          v-if="loadFailed"
          variant="warning"
          size="compact"
          :message="$t('knowledge.searchPanel.loadFailed')"
          data-testid="doc-load-error"
        />
        <KBSearchDocViewer
          class="flex-1"
          :result="activeResult"
          :content="viewerContent"
          :query="query"
          :loading="loadingDoc"
          :repository="repository"
          @open-similar="openSimilar"
        />
      </div>
    </div>

    <div v-else class="empty-state">
      <Icon name="search" aria-hidden="true" />
      <p>{{ $t('knowledge.searchPanel.noResultsFor') }} "{{ query }}"</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseSkeleton, BaseTooltip, ownValue } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import KBSearchDocViewer from './KBSearchDocViewer.vue'
import { KnowledgeRepository } from '@/models/repositories'
import type { SearchResult, KnowledgeDocument } from '@/stores/useKnowledgeStore'
import { createLogger } from '@/utils/debugUtils'
import { preferredScrollBehavior } from '@/composables/useReducedMotion'
import { formatManPageTitle } from '@/utils/formatHelpers'
import { highlightSnippet, scoreVariant } from '@/composables/knowledge/searchHighlight'

// A document whose list payload already holds this much text is shown without a fetch.
const FULL_CONTENT_MIN = 300

const logger = createLogger('KBSearchResultPanel')
const { t } = useI18n()

const props = defineProps<{
  results: SearchResult[]
  query: string
  loading: boolean
  repository: KnowledgeRepository
}>()

const emit = defineEmits<{
  (e: 'select', result: SearchResult): void
  (e: 'close'): void
}>()

const panelRef = ref<HTMLElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const selectedIndex = ref(-1)
const loadingDoc = ref(false)
const viewerContent = ref('')
// The newest document load failed: the viewer shows only the search excerpt, and says so.
const loadFailed = ref(false)

// A similar document opened from the viewer. It need not be in props.results, so it is held here and
// wins over the ranked selection until the user selects a ranked hit again or the results change.
const openedSimilar = ref<SearchResult | null>(null)
let contentRequest = 0 // only the newest document load may write the viewer

const activeResult = computed<SearchResult | null>(() =>
  openedSimilar.value ?? (selectedIndex.value >= 0 ? (props.results[selectedIndex.value] ?? null) : null),
)

const percent = (score: number) => Math.round(score * 100)
const titleOf = (r: SearchResult) =>
  formatManPageTitle(r.document?.title, r.document?.metadata?.factType, t) || t('knowledge.searchPanel.untitled')
const alsoInOf = (r: SearchResult) => (r.also_in ?? []).map((d) => d.title).join(', ')
const snippetOf = (r: SearchResult) =>
  highlightSnippet(r.highlights?.[0] ?? r.document?.content?.substring(0, 200) ?? '', props.query)

/** Empty the viewer and drop any load still in flight, so a late answer cannot refill it. */
function resetViewer(): void {
  contentRequest++
  loadingDoc.value = false
  loadFailed.value = false
  viewerContent.value = ''
}

watch(
  () => props.results,
  () => {
    selectedIndex.value = -1
    openedSimilar.value = null
    resetViewer()
  },
)

watch(selectedIndex, async (idx) => {
  openedSimilar.value = null
  if (idx < 0) {
    resetViewer()
    return
  }
  const result = props.results[idx]
  if (!result?.document) return
  emit('select', result)
  await loadDocumentContent(result.document)
  scrollListItemIntoView(idx)
})

function handleKeydown(event: KeyboardEvent): void {
  if (!props.results.length) return
  // A focused button (e.g. Close) keeps its native Enter activation.
  if (event.key === 'Enter' && event.target instanceof HTMLButtonElement) return
  const last = props.results.length - 1
  const moves: Record<string, () => void> = {
    ArrowDown: () => moveTo(Math.min(selectedIndex.value + 1, last)),
    ArrowUp: () => moveTo(Math.max(selectedIndex.value - 1, 0)),
    Enter: openSelected,
    Escape: () => emit('close'),
  }
  const move = ownValue(moves, event.key, undefined)
  if (!move) return
  event.preventDefault()
  move()
}

function openSelected(): void {
  if (activeResult.value) emit('select', activeResult.value)
}

/** Show a similar document in this panel, loading its text exactly as a ranked selection does. */
async function openSimilar(hit: SearchResult): Promise<void> {
  if (!hit.document) return
  openedSimilar.value = hit
  viewerContent.value = ''
  await loadDocumentContent(hit.document)
}

/**
 * Select a ranked hit. When the index does not change (re-click, or an arrow at either end) the
 * selectedIndex watcher does not run, so a similar document shown meanwhile is replaced here.
 */
function moveTo(index: number): void {
  if (index !== selectedIndex.value) {
    selectedIndex.value = index
    return
  }
  const result = props.results[index]
  if (!openedSimilar.value || !result?.document) return
  openedSimilar.value = null
  resetViewer()
  void loadDocumentContent(result.document)
}

function selectResult(index: number): void {
  moveTo(index)
  nextTick(() => panelRef.value?.focus())
}

async function loadDocumentContent(document: KnowledgeDocument): Promise<void> {
  if (!document.id) return
  const request = ++contentRequest
  loadFailed.value = false
  if (document.content && document.content.length >= FULL_CONTENT_MIN) {
    viewerContent.value = document.content
    loadingDoc.value = false
    return
  }
  loadingDoc.value = true
  try {
    const full = await props.repository.getDocument(document.id)
    if (request === contentRequest) viewerContent.value = full?.content ?? document.content ?? ''
  } catch (err) {
    logger.error('Failed to load document content:', err)
    if (request === contentRequest) {
      viewerContent.value = document.content ?? ''
      loadFailed.value = true
    }
  } finally {
    if (request === contentRequest) loadingDoc.value = false
  }
}

function scrollListItemIntoView(index: number): void {
  nextTick(() => {
    const item = listRef.value?.children[index] as HTMLElement | undefined
    // #14770: no glide for a user who asked for reduced motion; the item still comes into view.
    item?.scrollIntoView({ block: 'nearest', behavior: preferredScrollBehavior() })
  })
}
</script>

<style scoped>
.kb-search-result-panel {
  display: flex;
  flex-direction: column;
  max-block-size: 80vh;
  overflow: hidden;
  outline: none;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--spacing-2) var(--spacing-4);
  border-block-end: var(--bw) solid var(--line);
}

.panel-title {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text);
}

.query-label {
  font-style: normal;
  color: var(--text2);
}

.panel-body {
  display: grid;
  grid-template-columns: minmax(220px, 2fr) 3fr;
  flex: 1;
  min-block-size: 0;
}

.result-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: var(--spacing-2);
  list-style: none;
  overflow-y: auto;
  border-inline-end: var(--bw) solid var(--line);
}

.result-item {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
  padding: var(--spacing-2);
  border-radius: var(--radius-md);
  border-inline-start: 3px solid transparent;
  cursor: pointer;
}

.result-item:hover,
.result-item.selected {
  background: var(--surface2);
}

.result-item.selected {
  border-inline-start-color: var(--primary);
}

.result-item:focus-visible {
  outline: 3px solid var(--focus);
  outline-offset: 2px;
}

.result-item-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.result-rank {
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  color: var(--muted);
}

.result-title {
  flex: 1;
  min-inline-size: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text);
}

.result-item-meta {
  display: flex;
  gap: var(--spacing-3);
  font-size: var(--text-xs);
  color: var(--muted);
}

.result-snippet {
  margin: 0;
  font-size: var(--text-xs);
  line-height: 1.5;
  color: var(--text2);
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--spacing-2);
  padding: var(--spacing-8) var(--spacing-4);
  color: var(--muted);
}

.empty-state p {
  margin: 0;
  font-size: var(--text-sm);
}
</style>

<!-- The mark sits inside v-html content, which a scoped style cannot reach. -->
<style>
.kb-highlight {
  background-color: var(--kbsearch-highlight-bg);
  color: var(--kbsearch-highlight-text);
  border-radius: var(--radius-xs);
  padding: var(--spacing-0) var(--spacing-px);
  font-weight: 600;
}
</style>
