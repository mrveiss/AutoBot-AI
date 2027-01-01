// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The visibility chosen in the bulk edit dialog, and the teams it can name (#679, #24493).
 * The teams are the user's own: the only ones the server accepts from a non-admin.
 */
import { computed, ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('BulkScopeChoice')

export function useBulkScopeChoice() {
  const selectedScope = ref('private')
  const selectedGroupIds = ref<string[]>([])
  const userGroups = ref<Array<{ id: string; name: string }>>([])
  const groupsFailed = ref(false)

  // "Group" with no team ticked would make the entries readable by no team.
  const isComplete = computed(() =>
    selectedScope.value === 'group' ? selectedGroupIds.value.length > 0 : selectedScope.value.length > 0,
  )

  /** What to send. The selector keeps ticked teams when the scope moves on; only "group" uses them. */
  const choice = () => ({
    scope: selectedScope.value,
    groupIds: selectedScope.value === 'group' ? selectedGroupIds.value : [],
  })

  function reset(): void {
    selectedScope.value = 'private'
    selectedGroupIds.value = []
  }

  async function loadUserGroups(): Promise<void> {
    groupsFailed.value = false
    try {
      userGroups.value = await apiClient.call('get', '/api/user-management/teams/my-teams')
    } catch (error) {
      userGroups.value = []
      groupsFailed.value = true
      logger.warn('Could not read the teams for a bulk scope change:', error)
    }
  }

  return { selectedScope, selectedGroupIds, userGroups, groupsFailed, isComplete, choice, reset, loadUserGroups }
}
