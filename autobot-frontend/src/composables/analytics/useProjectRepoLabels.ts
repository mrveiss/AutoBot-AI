// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The Company OS project label of each code source (GH#11129), for the codebase analytics page.
 *
 * `/api/llc/projects/with-repos` needs org context, and this page is not a Company OS surface, so it carries no
 * implicit company header (#23167): the selected company is named explicitly, and nothing is requested without one.
 */
import { computed, ref, watch, type Ref } from 'vue'
import { useApiClient } from '@/plugins/api'
import { getSelectedCompanyId, orgScope } from '@/utils/orgContext'
import { createLogger } from '@/utils/debugUtils'
import { ownValue } from '@autobot/ui'

const logger = createLogger('useProjectRepoLabels')

interface ProjectWithRepo {
  id: string
  name: string
  code_source_id: string | null
}

export function useProjectRepoLabels(selectedSource: Ref<{ id: string } | null | undefined>) {
  const api = useApiClient()
  const codeSourceProjectMap = ref<Record<string, string>>(Object.create(null))

  let loadedFor = ''

  /** The labels of one company are not shown under another. */
  function dropOtherCompany(companyId: string): void {
    if (companyId === loadedFor) return
    codeSourceProjectMap.value = Object.create(null)
    loadedFor = ''
  }
  watch(getSelectedCompanyId, dropOtherCompany)

  async function loadProjectRepoMap(): Promise<void> {
    const companyId = getSelectedCompanyId()
    dropOtherCompany(companyId)
    if (!companyId) return
    try {
      const items = await api.get<ProjectWithRepo[]>('/api/llc/projects/with-repos', orgScope(companyId))
      if (getSelectedCompanyId() !== companyId) return // a late answer for another company
      const map: Record<string, string> = Object.create(null)
      for (const item of items) {
        if (item.code_source_id) map[item.code_source_id] = item.name
      }
      codeSourceProjectMap.value = map
      loadedFor = companyId
    } catch (err) {
      logger.warn('Failed to load project repo map', err)
    }
  }

  const selectedSourceProject = computed(() =>
    selectedSource.value ? ownValue(codeSourceProjectMap.value, selectedSource.value.id, null) : null,
  )

  return { codeSourceProjectMap, selectedSourceProject, loadProjectRepoMap }
}
