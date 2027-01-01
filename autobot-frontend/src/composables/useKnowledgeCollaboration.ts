// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Knowledge Collaboration Composable
 *
 * Issue #679: API client for hierarchical knowledge access control.
 */

import { ref, computed } from 'vue'
import { isHttpError } from '@autobot/ui'
import { ApiClient } from '@/utils/ApiClient'
import { extractErrorMessage } from '@/utils/errorExtract'
import { useLoadingState } from '@/composables/useLoadingState'
import { CATEGORY_DEFAULTS, getApiBase } from '@/config/ssot-config'
import i18n from '@/i18n'

export interface KnowledgeScope {
  scope: string
  description: string
}

export interface KnowledgeFact {
  id: string
  content: string
  title: string
  visibility: string
  metadata: Record<string, unknown>
}

export interface ShareRequest {
  user_ids?: string[]
  group_ids?: string[]
}

export interface PermissionsRequest {
  visibility: string
  organization_id?: string
  group_ids?: string[]
}

export interface AccessInfo {
  fact_id: string
  owner_id: string
  visibility: string
  access_level?: string | null
  organization_id?: string
  group_ids: string[]
  shared_with: string[]
  can_edit: boolean
  can_share: boolean
  can_delete: boolean
  has_access: boolean
}

export interface ScopedSearchOptions {
  top_k?: number
  mode?: string
  category?: string
  tags?: string[]
  min_score?: number
  enable_rag?: boolean
  enable_reranking?: boolean
}

export interface ScopedSearchResult {
  results: unknown[]
  total: number
}

/** The refusals of the sharing routes a person can act on. */
const SHARE_REFUSALS: Record<number, string> = {
  403: 'knowledge.share.notAllowed',
  404: 'knowledge.share.entryNotFound',
  409: 'knowledge.share.busy',
  503: 'knowledge.share.unavailable',
}

/** What a person reads when sharing is refused (#18906): always translated, never the server's own text. */
function refusalText(err: unknown, fallbackKey: string): string {
  const key = isHttpError(err) ? SHARE_REFUSALS[err.status] : undefined
  return i18n.global.t(key ?? fallbackKey)
}

export function useKnowledgeCollaboration() {
  const { isLoading: loading, wrap } = useLoadingState()
  const error = ref<string | null>(null)

  const apiClient = new ApiClient()

  const getFactsByScope = async (
    scope?: string,
    limit: number = 100,
    offset: number = 0
  ): Promise<{ facts: KnowledgeFact[]; count: number; total: number }> => {
    error.value = null
    return wrap(async () => {
      try {
        const params = new URLSearchParams({
          limit: limit.toString(),
          offset: offset.toString(),
        })

        if (scope) {
          params.append('scope', scope)
        }

        const response = await apiClient.get<{ facts: KnowledgeFact[]; count: number; total: number }>(
          `${getApiBase()}/knowledge/collaboration/facts?${params.toString()}`
        )

        return response
      } catch (err: unknown) {
        error.value = extractErrorMessage(err, i18n.global.t('knowledge.collaboration.errors.fetchFacts'))
        throw err
      }
    })
  }

  const getOrganizationFacts = async (
    organizationId: string,
    limit: number = 100,
    offset: number = 0
  ): Promise<{ facts: KnowledgeFact[]; count: number }> => {
    error.value = null
    return wrap(async () => {
      try {
        const params = new URLSearchParams({
          limit: limit.toString(),
          offset: offset.toString(),
        })

        const response = await apiClient.get<{ facts: KnowledgeFact[]; count: number }>(
          `${getApiBase()}/knowledge/collaboration/facts/organization/${organizationId}?${params.toString()}`
        )

        return response
      } catch (err: unknown) {
        error.value = extractErrorMessage(err, i18n.global.t('knowledge.collaboration.errors.fetchOrganizationFacts'))
        throw err
      }
    })
  }

  const getGroupFacts = async (
    groupId: string,
    limit: number = 100,
    offset: number = 0
  ): Promise<{ facts: KnowledgeFact[]; count: number }> => {
    error.value = null
    return wrap(async () => {
      try {
        const params = new URLSearchParams({
          limit: limit.toString(),
          offset: offset.toString(),
        })

        const response = await apiClient.get<{ facts: KnowledgeFact[]; count: number }>(
          `${getApiBase()}/knowledge/collaboration/facts/group/${groupId}?${params.toString()}`
        )

        return response
      } catch (err: unknown) {
        error.value = extractErrorMessage(err, i18n.global.t('knowledge.collaboration.errors.fetchGroupFacts'))
        throw err
      }
    })
  }

  const shareKnowledge = async (
    factId: string,
    shareRequest: ShareRequest
  ): Promise<Record<string, unknown>> => {
    error.value = null
    return wrap(async () => {
      try {
        const response = await apiClient.post<Record<string, unknown>>(
          `${getApiBase()}/knowledge/collaboration/facts/${factId}/share`,
          shareRequest
        )

        return response
      } catch (err: unknown) {
        error.value = refusalText(err, 'knowledge.collaboration.errors.share')
        throw err
      }
    })
  }

  const unshareKnowledge = async (
    factId: string,
    entityId: string,
    entityType: 'user' | 'group'
  ): Promise<Record<string, unknown>> => {
    error.value = null
    return wrap(async () => {
      try {
        const response = await apiClient.delete<Record<string, unknown>>(
          `${getApiBase()}/knowledge/collaboration/facts/${factId}/share/${entityId}?entity_type=${entityType}`
        )

        return response
      } catch (err: unknown) {
        error.value = refusalText(err, 'knowledge.collaboration.errors.unshare')
        throw err
      }
    })
  }

  const updatePermissions = async (
    factId: string,
    permissionsRequest: PermissionsRequest
  ): Promise<Record<string, unknown>> => {
    error.value = null
    return wrap(async () => {
      try {
        const response = await apiClient.put<Record<string, unknown>>(
          `${getApiBase()}/knowledge/collaboration/facts/${factId}/permissions`,
          permissionsRequest
        )

        return response
      } catch (err: unknown) {
        error.value = extractErrorMessage(err, i18n.global.t('knowledge.collaboration.errors.updatePermissions'))
        throw err
      }
    })
  }

  const getAccessInfo = async (factId: string): Promise<AccessInfo> => {
    error.value = null
    return wrap(async () => {
      try {
        const response = await apiClient.get<AccessInfo>(
          `${getApiBase()}/knowledge/collaboration/facts/${factId}/access`
        )

        return response
      } catch (err: unknown) {
        error.value = refusalText(err, 'knowledge.collaboration.errors.accessInfo')
        throw err
      }
    })
  }

  const getAccessibleScopes = async (): Promise<{
    user_id: string
    organization_id?: string
    group_count: number
    accessible_scopes: KnowledgeScope[]
  }> => {
    error.value = null
    return wrap(async () => {
      try {
        const response = await apiClient.get<{
          user_id: string
          organization_id?: string
          group_count: number
          accessible_scopes: KnowledgeScope[]
        }>(`${getApiBase()}/knowledge/search/accessible-scopes`)

        return response
      } catch (err: unknown) {
        error.value = extractErrorMessage(err, i18n.global.t('knowledge.collaboration.errors.accessibleScopes'))
        throw err
      }
    })
  }

  const scopedSearch = async (
    query: string,
    options: ScopedSearchOptions = {}
  ): Promise<ScopedSearchResult> => {
    error.value = null
    return wrap(async () => {
      try {
        const response = await apiClient.post<ScopedSearchResult>('/api/knowledge/search/scoped', {
          query,
          top_k: options.top_k || 10,
          mode: options.mode || CATEGORY_DEFAULTS.SEARCH_MODE_HYBRID,
          category: options.category,
          tags: options.tags,
          min_score: options.min_score || 0.0,
          enable_rag: options.enable_rag || false,
          enable_reranking: options.enable_reranking || false,
        })

        return response
      } catch (err: unknown) {
        error.value = extractErrorMessage(err, i18n.global.t('knowledge.collaboration.errors.search'))
        throw err
      }
    })
  }

  return {
    loading,
    error: computed(() => error.value),
    getFactsByScope,
    getOrganizationFacts,
    getGroupFacts,
    shareKnowledge,
    unshareKnowledge,
    updatePermissions,
    getAccessInfo,
    getAccessibleScopes,
    scopedSearch,
  }
}
