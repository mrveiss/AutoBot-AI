// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The company's tool shortfall (#14844): one row per (role, workflow). Only the newest answer lands. */
import { useApiClient } from '@/plugins/api'
import { useApiResource } from '@/composables/useApiResource'
import type { components } from '@/types/generated/api'

type ToolShortfall = components['schemas']['ToolShortfall']

export function useToolShortfall(companyId: () => string) {
  const api = useApiClient()
  const { data, error, isLoading, refresh } = useApiResource(
    async () => {
      const id = companyId()
      const body = await api.get<ToolShortfall>(`/api/llc/tools/${id}/shortfall`)
      // A reply of another shape is a failed read: an empty list would say "nothing is missing".
      if (!Array.isArray(body?.rows)) throw new Error('the shortfall response has no rows')
      return body.rows
    },
    { keepPreviousData: false },
  )
  return { rows: data, error, isLoading, load: refresh }
}
