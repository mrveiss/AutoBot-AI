// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * KnowledgeController - Manages knowledge base operations
 *
 * Provides a unified interface for knowledge base operations,
 * bridging the Pinia store with the KnowledgeRepository API layer.
 *
 * @author mrveiss
 */
import { useKnowledgeStore } from '@/stores/useKnowledgeStore'
import { useKnowledgeListStatus } from '@/stores/useKnowledgeListStatus'
import { useAppStore } from '@/stores/useAppStore'
import { knowledgeRepository } from '@/models/repositories/KnowledgeRepository'
import { DEFAULT_FACT_CATEGORY } from '@/models/repositories/knowledgeFactMapping'
import type {
  SearchKnowledgeRequest,
  AddTextRequest,
  AddUrlRequest,
  AddFileOptions
} from '@/models/repositories/KnowledgeRepository'
import type { KnowledgeDocument, SearchResult, SearchFilters } from '@/stores/useKnowledgeStore'
import { generateCategoryId } from '@/utils/ChatIdGenerator'
import { entryToDocument } from './knowledgeDocumentMapping'
import { createLogger } from '@/utils/debugUtils'
import { wordTokenList } from '@/utils/wordTokens'
import i18n from '@/i18n'
import { proposeSelectedDelete } from './selectedDelete'

// Create scoped logger for KnowledgeController
const logger = createLogger('KnowledgeController')

export class KnowledgeController {
  // FIXED: Lazy initialization - stores only created when accessed, not at module load
  // This prevents "composables can only be called in setup()" error
  private _knowledgeStore?: ReturnType<typeof useKnowledgeStore>
  private _appStore?: ReturnType<typeof useAppStore>

  private get knowledgeStore() {
    if (!this._knowledgeStore) {
      this._knowledgeStore = useKnowledgeStore()
    }
    return this._knowledgeStore
  }

  private get appStore() {
    if (!this._appStore) {
      this._appStore = useAppStore()
    }
    return this._appStore
  }

  // Search operations
  async performSearch(query?: string): Promise<void> {
    const searchQuery = query || this.knowledgeStore.searchQuery
    if (!searchQuery.trim()) return

    try {
      this.knowledgeStore.setSearching(true)
      this.knowledgeStore.updateSearchQuery(searchQuery)

      // Build search request with proper typing
      const searchRequest: SearchKnowledgeRequest = {
        query: searchQuery,
        limit: 20
      }

      const results = await knowledgeRepository.searchKnowledge(searchRequest)
      this.knowledgeStore.updateSearchResults(results)

      // Update search suggestions based on results
      if (results.length > 0) {
        const suggestions = results.slice(0, 5).map(result =>
          this.extractKeywords(result.document.title || result.document.content)
        ).flat().slice(0, 8)

        this.knowledgeStore.setSearchSuggestions([...new Set(suggestions)])
      }

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Search failed: ${errorMessage}`)
      throw error
    } finally {
      this.knowledgeStore.setSearching(false)
    }
  }

  async getSearchSuggestions(query: string): Promise<void> {
    try {
      const suggestions = await knowledgeRepository.getSearchSuggestions(query, 8)
      this.knowledgeStore.setSearchSuggestions(suggestions)
    } catch (error) {
      logger.warn('Failed to get search suggestions:', error)
    }
  }

  clearSearch(): void {
    this.knowledgeStore.clearSearch()
  }

  // Document operations
  async addTextDocument(
    content: string,
    title?: string,
    category?: string,
    tags?: string[],
    accessOptions?: { access_level?: string; visibility?: string }
  ): Promise<string> {
    try {
      // Build request with proper typing (Issue #685: hierarchical access)
      const request: AddTextRequest = {
        content,
        title: title || this.generateTitleFromContent(content),
        category: category || DEFAULT_FACT_CATEGORY,
        tags: tags || [],
        access_level: accessOptions?.access_level || 'user',
        visibility: accessOptions?.visibility || 'private'
      }

      const result = await knowledgeRepository.addTextToKnowledge(request)

      // The list is a server read: rebuild it, never append a local copy (#17530)
      await this.loadAllDocuments()
      return result.document_id ?? ''

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to add document: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  async addUrlDocument(url: string, category?: string, tags?: string[]): Promise<string> {
    try {

      // Build request with proper typing
      const request: AddUrlRequest = {
        url,
        category: category || 'Web Content',
        tags: tags || []
      }

      const result = await knowledgeRepository.addUrlToKnowledge(request)

      await this.loadAllDocuments()
      return result.document_id ?? ''

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to add URL: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  /** `reload: false` lets a batch upload re-read the list once at the end instead of once per file. */
  async addFileDocument(file: File, category?: string, tags?: string[], reload = true): Promise<string> {
    try {

      // Build options with proper typing
      const options: AddFileOptions = {
        category: category || 'Uploads',
        tags: tags || []
      }

      const result = await knowledgeRepository.addFileToKnowledge(file, options)

      if (reload) await this.loadAllDocuments()
      return result.document_id ?? ''

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to upload file: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  async updateDocument(documentId: string, updates: Partial<KnowledgeDocument>): Promise<void> {
    try {
      await knowledgeRepository.updateDocument(documentId, updates)
      this.knowledgeStore.updateDocument(documentId, updates)

      if (updates.category) {
        await this.refreshStats()
      }

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to update document: ${errorMessage}`)
      throw error
    }
  }

  async deleteDocument(documentId: string): Promise<void> {
    try {

      await knowledgeRepository.deleteDocument(documentId)
      this.knowledgeStore.deleteDocument(documentId)

      await this.refreshStats()

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to delete document: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  /** #21886, #21383: propose deleting exactly the selected documents; the rows stay until a human approves. */
  async bulkDeleteDocuments(documentIds: string[]): Promise<void> {
    await proposeSelectedDelete(documentIds, {
      notify: message => this.appStore.addSystemNotification({
        title: i18n.global.t('knowledge.entries.deleteTitle'), message, severity: 'info' }),
      fail: message => this.appStore.setGlobalError(message),
      dropRows: ids => this.knowledgeStore.bulkDeleteDocuments(ids),
      resync: async () => { await this.loadAllDocuments(); await this.refreshStats() },
      stillListed: ids => this.knowledgeStore.documents.some(doc => ids.includes(doc.id)),
    })
  }

  // Issue #747: Bulk update operations
  async bulkUpdateCategory(documentIds: string[], category: string): Promise<void> {
    try {

      // Issue #821: Use allSettled so one failure doesn't abort remaining updates
      const results = await Promise.allSettled(
        documentIds.map(id => knowledgeRepository.updateDocument(id, { category }))
      )

      // Update local store only for successful updates
      const failed: string[] = []
      results.forEach((result, index) => {
        if (result.status === 'fulfilled') {
          this.knowledgeStore.updateDocument(documentIds[index], { category })
        } else {
          failed.push(documentIds[index])
        }
      })

      if (failed.length > 0) {
        logger.warn(`${failed.length}/${documentIds.length} category updates failed`)
        this.appStore.setGlobalError(`${failed.length} of ${documentIds.length} updates failed`)
      }

      await this.refreshStats()

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to update categories: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  async bulkAddTags(documentIds: string[], tagsToAdd: string[]): Promise<void> {
    try {

      // Get current documents and add new tags
      const updates = documentIds.map(id => {
        const doc = this.knowledgeStore.documents.find(d => d.id === id)
        if (!doc) return null

        const currentTags = doc.tags || []
        const newTags = [...new Set([...currentTags, ...tagsToAdd])]

        return { id, tags: newTags }
      }).filter(Boolean) as Array<{ id: string; tags: string[] }>

      // Update each document
      await Promise.all(
        updates.map(({ id, tags }) => knowledgeRepository.updateDocument(id, { tags }))
      )

      // Update local store
      updates.forEach(({ id, tags }) => {
        this.knowledgeStore.updateDocument(id, { tags })
      })

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to add tags: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  async bulkRemoveTags(documentIds: string[], tagsToRemove: string[]): Promise<void> {
    try {

      // Get current documents and remove specified tags
      const updates = documentIds.map(id => {
        const doc = this.knowledgeStore.documents.find(d => d.id === id)
        if (!doc) return null

        const currentTags = doc.tags || []
        const newTags = currentTags.filter(tag => !tagsToRemove.includes(tag))

        return { id, tags: newTags }
      }).filter(Boolean) as Array<{ id: string; tags: string[] }>

      // Update each document
      await Promise.all(
        updates.map(({ id, tags }) => knowledgeRepository.updateDocument(id, { tags }))
      )

      // Update local store
      updates.forEach(({ id, tags }) => {
        this.knowledgeStore.updateDocument(id, { tags })
      })

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to remove tags: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  // Category operations
  async loadCategories(): Promise<void> {
    try {
      // Issue #5215: switch to /api/knowledge_base/categories — the stats
      // endpoint returns category names as a bare string list with no
      // document_count, so populating cards from `stats.categories.map(cat =>
      // cat.document_count)` was yielding undefined everywhere.
      const categoryRows = await knowledgeRepository.getCategories()

      this.knowledgeStore.categories = categoryRows.map(cat => ({
        id: cat.id ?? generateCategoryId(),
        name: cat.name,
        description: `Documents related to ${cat.name}`,
        documentCount: cat.count ?? 0,
        updatedAt: new Date()
      }))

    } catch (error: unknown) {
      logger.warn('Failed to load categories:', error)
    }
  }

  addCategory(name: string, description?: string): void {
    this.knowledgeStore.addCategory({
      name,
      description: description || `Documents related to ${name}`
    })
  }

  // Filter operations
  updateFilters(filters: Partial<SearchFilters>): void {
    this.knowledgeStore.updateFilters(filters)
  }

  clearFilters(): void {
    this.knowledgeStore.clearFilters()
  }

  toggleAdvancedSearch(): void {
    this.knowledgeStore.toggleAdvancedSearch()
  }

  // Statistics and maintenance
  async refreshStats(): Promise<void> {
    try {
      // Issue #5215: the stats/basic endpoint doesn't provide per-category
      // counts, so refreshing category totals has to go through the dedicated
      // /categories endpoint which actually returns {name, count, id} rows.
      const categoryRows = await knowledgeRepository.getCategories()

      categoryRows.forEach(catStat => {
        const category = this.knowledgeStore.categories.find(c => c.name === catStat.name)
        if (category) {
          category.documentCount = catStat.count ?? 0
        }
      })

    } catch (error) {
      logger.warn('Failed to refresh stats:', error)
    }
  }

  // Load all documents. Reads never overlap: a call made while one is in flight queues ONE
  // follow-up read that starts after it settles (so it sees any write made since), and every
  // queued caller shares it. A slow earlier response therefore cannot overwrite a later one.
  private documentsRead: Promise<void> | null = null
  private documentsReread: Promise<void> | null = null

  loadAllDocuments(): Promise<void> {
    if (this.documentsRead) {
      this.documentsReread ??= this.documentsRead.then(() => {
        this.documentsReread = null
        return this.loadAllDocuments()
      })
      return this.documentsReread
    }
    this.documentsRead = this.readAllDocuments().finally(() => {
      this.documentsRead = null
    })
    return this.documentsRead
  }

  private async readAllDocuments(): Promise<void> {
    this.knowledgeStore.isLoading = true
    const listStatus = useKnowledgeListStatus()
    try {
      const response = await knowledgeRepository.getAllEntries()
      logger.debug('Knowledge entries response:', response)

      if (response.success && response.entries) {
        // The one write to the document list: a server read (#17530)
        const documents = response.entries.map(entryToDocument).filter((d): d is KnowledgeDocument => d !== null)
        this.knowledgeStore.setDocuments(documents)
        listStatus.loaded(response.truncated)
        if (response.truncated) logger.warn('Knowledge entries list truncated; more entries exist on the server')

        await this.refreshStats()
      } else {
        listStatus.failed() // an unsuccessful read leaves the list stale, as a thrown one does
      }
    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      logger.error('Failed to load documents:', error)
      listStatus.failed()
      this.appStore.setGlobalError(i18n.global.t('knowledge.entries.loadFailed', { error: errorMessage }))
    } finally {
      this.knowledgeStore.isLoading = false
    }
  }

  async getDetailedStats(): Promise<unknown> {
    try {
      return await knowledgeRepository.getDetailedKnowledgeStats()
    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Failed to get statistics: ${errorMessage}`)
      throw error
    }
  }

  async exportKnowledgeBase(): Promise<Blob> {
    try {
      return await knowledgeRepository.exportKnowledge()
    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Export failed: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  async cleanupKnowledgeBase(): Promise<void> {
    try {

      await knowledgeRepository.cleanupKnowledge()
      await this.refreshStats()

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Cleanup failed: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  async reindexKnowledgeBase(): Promise<void> {
    try {

      await knowledgeRepository.reindexKnowledgeBase()
      await this.refreshStats()

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Reindexing failed: ${errorMessage}`)
      throw error
    } finally {
    }
  }

  // Helper methods
  private generateTitleFromContent(content: string): string {
    // Extract first sentence or first 50 characters
    const firstSentence = content.split(/[.!?]/)[0]
    if (firstSentence.length > 3 && firstSentence.length <= 50) {
      return firstSentence.trim()
    }

    return content.substring(0, 50).trim() + (content.length > 50 ? '...' : '')
  }

  private extractKeywords(text: string): string[] {
    // Simple keyword extraction (could be enhanced with NLP)
    const words = wordTokenList(text, { splitUnderscore: false })
      .filter(word => word.length > 3)
      .filter(word => !this.isStopWord(word))

    // Return most frequent words
    const wordCount = new Map<string, number>()
    words.forEach(word => {
      wordCount.set(word, (wordCount.get(word) || 0) + 1)
    })

    return Array.from(wordCount.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5)
      .map(([word]) => word)
  }

  private isStopWord(word: string): boolean {
    // Issue #821: Expanded stop word list to improve keyword quality
    const stopWords = [
      'the', 'and', 'but', 'for', 'with', 'from', 'this', 'that', 'will', 'have', 'been', 'are',
      'was', 'were', 'has', 'had', 'does', 'did', 'can', 'could', 'would', 'should', 'shall',
      'not', 'than', 'then', 'when', 'where', 'which', 'what', 'who', 'whom', 'how', 'why',
      'into', 'about', 'over', 'after', 'before', 'between', 'under', 'also', 'only', 'very',
      'just', 'being', 'more', 'most', 'some', 'such', 'each', 'other', 'their', 'there',
      'here', 'they', 'them', 'these', 'those', 'your', 'your', 'make', 'like', 'many'
    ]
    return stopWords.includes(word)
  }

  // Validation
  validateDocument(document: Partial<KnowledgeDocument>): { valid: boolean; errors: string[] } {
    const errors: string[] = []

    if (!document.content?.trim()) {
      errors.push('Content is required')
    }

    if (document.content && document.content.length < 10) {
      errors.push('Content must be at least 10 characters')
    }

    if (document.title && document.title.length > 200) {
      errors.push('Title must be less than 200 characters')
    }

    if (document.tags && document.tags.length > 20) {
      errors.push('Maximum 20 tags allowed')
    }

    return {
      valid: errors.length === 0,
      errors
    }
  }

  // Advanced search with suggestions
  async performAdvancedSearch(params: {
    query: string
    categories?: string[]
    tags?: string[]
    types?: string[]
    similarityThreshold?: number
  }): Promise<void> {
    try {
      this.knowledgeStore.setSearching(true)

      const searchRequest: SearchKnowledgeRequest = {
        query: params.query,
        limit: 50,
        filters: {
          categories: params.categories,
          tags: params.tags,
          types: params.types
        }
      }

      const results = await knowledgeRepository.searchKnowledge(searchRequest)

      // Filter by similarity threshold if provided
      const filteredResults = params.similarityThreshold
        ? results.filter(result => result.score >= params.similarityThreshold!)
        : results

      this.knowledgeStore.updateSearchResults(filteredResults)

    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      this.appStore.setGlobalError(`Advanced search failed: ${errorMessage}`)
      throw error
    } finally {
      this.knowledgeStore.setSearching(false)
    }
  }

  // Get similar documents
  async getSimilarDocuments(documentId: string): Promise<SearchResult[]> {
    try {
      return await knowledgeRepository.getSimilarDocuments(documentId, 5)
    } catch (error: unknown) {
      logger.warn('Failed to get similar documents:', error)
      return []
    }
  }
}
