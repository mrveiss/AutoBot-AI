// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** What the ChromaDB explorer lists, as `/api/knowledge/chroma` answers it. */
export interface CollectionMetadata {
  name: string
  count: number
  metadata: Record<string, unknown> | null
}

export interface DocumentItem {
  id: string
  document: string | null
  metadata: Record<string, unknown> | null
  embedding_dim: number | null
  quarantined: boolean
}

export interface SearchResultItem extends Omit<DocumentItem, 'embedding_dim'> {
  distance: number | null
}

/** `error` on a successful answer says the list is incomplete (#23872). */
export interface DocumentsResponse {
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
}

export interface SearchResponse {
  success: boolean
  data: SearchResultItem[]
  query: string
  error?: string
}
