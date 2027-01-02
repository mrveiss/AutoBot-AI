<template>
  <div class="chroma-explorer">
    <!-- Header -->
    <div class="explorer-header">
      <div class="header-title">
        <svg class="header-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
            d="M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4m0 5c0 2.21-3.582 4-8 4s-8-1.79-8-4" />
        </svg>
        <h1>ChromaDB Explorer</h1>
      </div>
      <p class="header-subtitle">{{ $t('knowledge.chromaExplorer.subtitle') }}</p>
    </div>

    <!-- Error Alert -->
    <div v-if="errorMessage" class="error-alert" role="alert">
      <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
          d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
      </svg>
      <span>{{ errorMessage }}</span>
      <button @click="clearError()" :aria-label="'Close error'">
        <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
        </svg>
      </button>
    </div>

    <!-- Main Content -->
    <div class="explorer-content">
      <!-- Collections List -->
      <div class="collections-panel" :class="{ collapsed: selectedCollection }">
        <div class="panel-header">
          <h2>Collections</h2>
          <button
            @click="loadCollections"
            :disabled="isLoading"
            class="refresh-btn"
            :aria-label="'Refresh collections'"
          >
            <svg :class="{ spinning: isLoading }" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
          </button>
        </div>

        <div v-if="isLoading && collections.length === 0" class="loading-state">
          <div class="spinner"></div>
          <p>Loading collections...</p>
        </div>

        <div v-else-if="collections.length === 0" class="empty-state">
          <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
              d="M20 13V6a2 2 0 00-2-2H6a2 2 0 00-2 2v7m16 0v5a2 2 0 01-2 2H6a2 2 0 01-2-2v-5m16 0h-2.586a1 1 0 00-.707.293l-2.414 2.414a1 1 0 01-.707.293h-3.172a1 1 0 01-.707-.293l-2.414-2.414A1 1 0 006.586 13H4" />
          </svg>
          <p>No collections found</p>
        </div>

        <ChromaCollectionList
          v-else
          :collections="collections"
          :selected-name="selectedCollection?.name"
          @select="selectCollection"
        />
      </div>

      <!-- Collection Details -->
      <div v-if="selectedCollection" class="details-panel">
        <!-- Collection Header -->
        <div class="details-header">
          <button @click="selectedCollection = null" class="back-btn">
            <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
            </svg>
            <span>Back</span>
          </button>
          <h2>{{ selectedCollection.name }}</h2>
        </div>

        <!-- Collection Stats -->
        <div class="collection-stats">
          <div class="stat-card">
            <span class="stat-label">Documents</span>
            <span class="stat-value">{{ selectedCollection.count }}</span>
          </div>
          <div v-if="selectedCollection.metadata" class="stat-card">
            <span class="stat-label">Metadata</span>
            <span class="stat-value">{{ Object.keys(selectedCollection.metadata).length }} fields</span>
          </div>
        </div>

        <!-- Search Panel -->
        <div class="search-panel">
          <h3>Search Documents</h3>
          <div class="search-controls">
            <input
              v-model="searchQuery"
              @keyup.enter="performSearch"
              type="text"
              placeholder="Enter search query..."
              class="search-input"
            />
            <input
              v-model.number="searchLimit"
              type="number"
              min="1"
              max="100"
              placeholder="Results"
              class="search-limit"
            />
            <button
              @click="performSearch"
              :disabled="!searchQuery || isSearching"
              class="search-btn"
            >
              <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                  d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
              </svg>
              <span>Search</span>
            </button>
          </div>

          <!-- Search Results -->
          <div v-if="searchResults.length > 0" class="search-results">
            <div class="results-header">
              <h4>{{ searchResults.length }} results</h4>
              <button @click="clearSearch" class="clear-btn">Clear</button>
            </div>
            <div
              v-for="result in searchResults"
              :key="result.id"
              class="search-result-item"
            >
              <div class="result-header">
                <span class="result-id">{{ result.id }}</span>
                <ResearchQuarantineBadge v-if="result.quarantined" />
                <span v-if="result.distance !== null" class="result-distance">
                  {{ result.distance.toFixed(4) }}
                </span>
              </div>
              <p v-if="result.document" class="result-document">{{ result.document }}</p>
              <BaseButton
                v-if="!result.quarantined"
                variant="secondary"
                size="sm"
                data-testid="show-similar"
                @click="focused = { id: result.id }"
              >
                {{ $t('knowledge.chromaExplorer.map.showSimilar') }}
              </BaseButton>
              <div v-if="result.metadata" class="result-metadata">
                <span class="metadata-label">Metadata:</span>
                <code>{{ JSON.stringify(result.metadata, null, 2) }}</code>
              </div>
            </div>
          </div>
        </div>

        <!-- Vector space (#17570) -->
        <VectorProjectionPanel :key="selectedCollection.name" :collection="selectedCollection.name" :focus="focused" />

        <!-- Documents Browser -->
        <div class="documents-panel">
          <div class="panel-controls">
            <h3>Documents</h3>
            <div class="pagination-controls">
              <button
                @click="prevPage"
                :disabled="currentPage === 0 || isLoadingDocuments"
                class="page-btn"
              >
                <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
                </svg>
              </button>
              <span class="page-info">
                Page {{ currentPage + 1 }} ({{ currentOffset + 1 }}-{{ Math.min(currentOffset + pageSize, selectedCollection.count) }} of {{ selectedCollection.count }})
              </span>
              <button
                @click="nextPage"
                :disabled="currentOffset + pageSize >= selectedCollection.count || isLoadingDocuments"
                class="page-btn"
              >
                <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" />
                </svg>
              </button>
            </div>
          </div>

          <div v-if="isLoadingDocuments" class="loading-state">
            <div class="spinner"></div>
            <p>Loading documents...</p>
          </div>

          <div v-else-if="documents.length === 0" class="empty-state">
            <p>No documents found</p>
          </div>

          <div v-else class="documents-list">
            <div
              v-for="(doc, idx) in documents"
              :key="doc.id"
              class="document-item"
            >
              <div class="document-header">
                <span class="document-id">{{ doc.id }}</span>
                <ResearchQuarantineBadge v-if="doc.quarantined" />
                <span v-if="doc.embedding_dim" class="embedding-info">
                  {{ doc.embedding_dim }}D embedding
                </span>
              </div>
              <p v-if="doc.document" class="document-content">{{ doc.document }}</p>
              <div v-if="doc.metadata && Object.keys(doc.metadata).length > 0" class="document-metadata">
                <button @click="toggleMetadata(idx)" class="metadata-toggle">
                  <svg :class="{ rotated: expandedDocs.has(idx) }" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" />
                  </svg>
                  <span>Metadata</span>
                </button>
                <pre v-if="expandedDocs.has(idx)" class="metadata-content">{{ JSON.stringify(doc.metadata, null, 2) }}</pre>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Empty State (no collection selected) -->
      <div v-else class="empty-selection">
        <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
            d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10" />
        </svg>
        <p>Select a collection to explore its documents</p>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import ChromaCollectionList from './ChromaCollectionList.vue'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { useTransientError } from '@/composables/useTransientError'
import ResearchQuarantineBadge from './ResearchQuarantineBadge.vue'
import VectorProjectionPanel from './VectorProjectionPanel.vue'
import { BaseButton } from '@autobot/ui'

const logger = createLogger('ChromaDBExplorer')
const apiClient = useApiClient()

// Data
interface CollectionMetadata {
  name: string
  count: number
  metadata: Record<string, unknown> | null
}

interface DocumentItem {
  id: string
  document: string | null
  metadata: Record<string, unknown> | null
  embedding_dim: number | null
  quarantined: boolean
}

interface SearchResultItem extends Omit<DocumentItem, 'embedding_dim'> {
  distance: number | null
}

const collections = ref<CollectionMetadata[]>([])
const selectedCollection = ref<CollectionMetadata | null>(null)
const documents = ref<DocumentItem[]>([])
const searchResults = ref<SearchResultItem[]>([])
const isLoading = ref(false)
const isLoadingDocuments = ref(false)
const isSearching = ref(false)
const { message: errorMessage, show: showError, clear: clearError } = useTransientError(5000)
const currentPage = ref(0)
const currentOffset = ref(0)
const pageSize = ref(50)
const searchQuery = ref('')
const searchLimit = ref(10)
const expandedDocs = ref(new Set<number>())
const focused = ref<{ id: string } | null>(null)

// Methods
async function loadCollections() {
  isLoading.value = true
  clearError()

  try {
    const response = await apiClient.get<{ success: boolean; data: CollectionMetadata[]; error?: string }>(
      '/api/knowledge/chroma/collections'
    )
    if (response.success && response.data) {
      collections.value = response.data
      logger.info(`Loaded ${collections.value.length} collections`)
    } else {
      showError(response.error || 'Failed to load collections')
    }
  } catch (error) {
    logger.error('Failed to load collections:', error)
    showError(error instanceof Error ? error.message : 'Failed to load collections')
  } finally {
    isLoading.value = false
  }
}

async function selectCollection(collection: CollectionMetadata) {
  selectedCollection.value = collection
  currentPage.value = 0
  currentOffset.value = 0
  searchResults.value = []
  searchQuery.value = ''
  focused.value = null
  await loadDocuments()
}

async function loadDocuments() {
  if (!selectedCollection.value) return

  isLoadingDocuments.value = true
  clearError()

  try {
    const params = new URLSearchParams({
      limit: String(pageSize.value),
      offset: String(currentOffset.value)
    })
    const response = await apiClient.get<{
      success: boolean
      data: {
        ids: string[]
        documents: (string | null)[]
        metadatas: (Record<string, unknown> | null)[]
        embedding_dim: number | null
        quarantined_ids?: string[]
      }
      total: number
      error?: string
    }>(
      `/api/knowledge/chroma/collections/${selectedCollection.value.name}/documents?${params}`
    )

    if (response.success && response.data) {
      const { ids, documents: docs, metadatas, embedding_dim, quarantined_ids = [] } = response.data

      documents.value = ids.map((id: string, idx: number) => ({
        id,
        document: docs?.[idx] || null,
        metadata: metadatas?.[idx] || null,
        embedding_dim: embedding_dim || null,
        quarantined: quarantined_ids.includes(id)
      }))

      logger.info(`Loaded ${documents.value.length} documents`)
    } else {
      showError(response.error || 'Failed to load documents')
    }
  } catch (error) {
    logger.error('Failed to load documents:', error)
    showError(error instanceof Error ? error.message : 'Failed to load documents')
  } finally {
    isLoadingDocuments.value = false
  }
}

async function performSearch() {
  if (!selectedCollection.value || !searchQuery.value) return

  isSearching.value = true
  clearError()

  try {
    const response = await apiClient.post<{
      success: boolean
      data: SearchResultItem[]
      query: string
      error?: string
    }>(
      `/api/knowledge/chroma/collections/${selectedCollection.value.name}/search`,
      {
        query: searchQuery.value,
        n_results: searchLimit.value
      }
    )

    if (response.success && response.data) {
      searchResults.value = response.data
      logger.info(`Found ${searchResults.value.length} search results`)
    } else {
      showError(response.error || 'Search failed')
    }
  } catch (error) {
    logger.error('Search failed:', error)
    showError(error instanceof Error ? error.message : 'Search failed')
  } finally {
    isSearching.value = false
  }
}

function clearSearch() {
  searchResults.value = []
  searchQuery.value = ''
}

function nextPage() {
  if (!selectedCollection.value) return
  if (currentOffset.value + pageSize.value >= selectedCollection.value.count) return

  currentOffset.value += pageSize.value
  currentPage.value++
  loadDocuments()
}

function prevPage() {
  if (currentOffset.value === 0) return

  currentOffset.value = Math.max(0, currentOffset.value - pageSize.value)
  currentPage.value = Math.max(0, currentPage.value - 1)
  loadDocuments()
}

function toggleMetadata(idx: number) {
  if (!expandedDocs.value.delete(idx)) expandedDocs.value.add(idx)
}

onMounted(loadCollections)
</script>

<style scoped src="./styles/chroma-explorer.css"></style>
