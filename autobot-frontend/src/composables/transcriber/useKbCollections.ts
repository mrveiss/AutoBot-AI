// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The Knowledge Base collections a transcript can be pushed into, to choose from rather than type (#17533). */
import { ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useKbCollections')

export interface KbCollection {
  id: string
  name: string
}

export function useKbCollections() {
  const collections = ref<KbCollection[]>([])
  const failed = ref(false)

  async function load(): Promise<void> {
    failed.value = false
    try {
      const answer = await apiClient.call('get', '/api/knowledge_base/collections', { query: { limit: 1000 } })
      const rows = (answer?.collections ?? []) as Partial<KbCollection>[]
      collections.value = rows.filter((row): row is KbCollection => !!row.id && !!row.name)
    } catch (err) {
      logger.warn('Failed to list the knowledge base collections', err)
      failed.value = true
    }
  }

  return { collections, failed, load }
}
