// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The company's tool catalogue (#14852): registry identity plus the company's own facts. */
import { useApiClient } from '@/plugins/api'
import { useApiResource } from '@/composables/useApiResource'
import type { components } from '@/types/generated/api'

export type ToolCatalogueEntry = components['schemas']['ToolCatalogueEntry']

export function useToolCatalogue(companyId: () => string) {
  const api = useApiClient()
  const { data, error, isLoading, refresh } = useApiResource(
    async () => {
      const id = companyId()
      const rows = await api.get<ToolCatalogueEntry[]>(`/api/llc/tools/${id}`)
      if (!Array.isArray(rows)) throw new Error('the catalogue response is not a list')
      return rows
    },
    { keepPreviousData: false },
  )
  return { entries: data, error, isLoading, load: refresh }
}
