// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The map of a collection's vector space and the neighbours of one document (#17570).
 *
 * A reply that arrives after a newer question was asked is dropped, so a slow map or an earlier
 * document's neighbours never overwrite what the reader chose since.
 */

import { ref } from 'vue'
import { useLatestRequest } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useVectorProjection')

export type ProjectionMethod = 'pca' | 'tsne'

export interface VectorRow {
  id: string
  preview: string
  metadata: Record<string, string | number | boolean>
}

export interface ProjectionPoint extends VectorRow {
  x: number
  y: number
}

export interface NeighbourRow extends VectorRow {
  distance: number
}

export interface CollectionMap {
  points: ProjectionPoint[]
  sample_size: number
  sample_cap: number
  total: number
  min_points: number
  error?: string | null
}

export function useVectorProjection(collection: string) {
  const apiClient = useApiClient()
  const mapRequests = useLatestRequest()
  const nearRequests = useLatestRequest()

  const map = ref<CollectionMap | null>(null)
  const mapLoading = ref(false)
  const mapFailed = ref(false)
  const selectedId = ref<string | null>(null)
  const neighbours = ref<NeighbourRow[]>([])
  const nearLoading = ref(false)
  const nearFailed = ref(false)

  async function loadMap(method: ProjectionMethod): Promise<void> {
    const token = mapRequests.begin()
    mapLoading.value = true
    mapFailed.value = false
    try {
      const found = await apiClient.post<CollectionMap>(
        `/api/knowledge/chroma/collections/${encodeURIComponent(collection)}/projection`,
        { method }
      )
      if (mapRequests.isCurrent(token)) map.value = found
    } catch (error) {
      logger.error('Failed to load the collection map:', error)
      if (mapRequests.isCurrent(token)) {
        map.value = null
        mapFailed.value = true
      }
    } finally {
      if (mapRequests.isCurrent(token)) mapLoading.value = false
    }
  }

  async function select(id: string): Promise<void> {
    const token = nearRequests.begin()
    selectedId.value = id
    neighbours.value = []
    nearLoading.value = true
    nearFailed.value = false
    try {
      const found = await apiClient.get<{ neighbours: NeighbourRow[] }>(
        `/api/knowledge/chroma/collections/${encodeURIComponent(collection)}/documents/${encodeURIComponent(id)}/neighbours?k=10`
      )
      if (nearRequests.isCurrent(token)) neighbours.value = found.neighbours
    } catch (error) {
      logger.error('Failed to load the nearest documents:', error)
      if (nearRequests.isCurrent(token)) nearFailed.value = true
    } finally {
      if (nearRequests.isCurrent(token)) nearLoading.value = false
    }
  }

  return { map, mapLoading, mapFailed, loadMap, selectedId, neighbours, nearLoading, nearFailed, select }
}
