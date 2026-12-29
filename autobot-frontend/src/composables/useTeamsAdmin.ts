// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The teams of one organization and their members, for a platform admin (#22216). The organization is named with
 * every request: the server looks up a team only within it.
 */
import { ref } from 'vue'
import { useLatestRequest } from '@/composables/useLatestRequest'
import type { components } from '@/types/generated/api'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { orgScope } from '@/utils/orgContext'

type Schemas = components['schemas']
export type Team = Schemas['TeamResponse']
export type TeamMember = Schemas['MemberResponse']
export type TeamCandidate = Schemas['UserSearchResult']

/** `TeamService.VALID_ROLES`. */
export const TEAM_ROLES = ['owner', 'admin', 'member'] as const
export type TeamRole = (typeof TEAM_ROLES)[number]

export const TEAMS_PER_PAGE = 20
/** The most people that the search returns at once. */
export const MOST_CANDIDATES = 50

const logger = createLogger('useTeamsAdmin')

export const teamsApi = {
  create: (org: string, name: string, description: string) =>
    apiClient.call('post', '/api/user-management/teams', {
      body: { name, description, is_default: false },
      ...orgScope(org),
    }),
  members: (org: string, team: string) =>
    apiClient.call('get', '/api/user-management/teams/{team_id}/members', { path: { team_id: team }, ...orgScope(org) }),
  addMember: (org: string, team: string, user: string, role: TeamRole) =>
    apiClient.call('post', '/api/user-management/teams/{team_id}/members/{user_id}', {
      path: { team_id: team, user_id: user },
      query: { role },
      ...orgScope(org),
    }),
  changeRole: (org: string, team: string, user: string, role: TeamRole) =>
    apiClient.call('patch', '/api/user-management/teams/{team_id}/members/{user_id}', {
      path: { team_id: team, user_id: user },
      body: { role },
      ...orgScope(org),
    }),
  removeMember: (org: string, team: string, user: string) =>
    apiClient.call('delete', '/api/user-management/teams/{team_id}/members/{user_id}', {
      path: { team_id: team, user_id: user },
      ...orgScope(org),
    }),
  /** People of the organization by name; throws when the search itself failed. */
  candidates: async (org: string, name: string): Promise<TeamCandidate[]> => {
    const found = await apiClient.call('get', '/api/user-management/users/search', {
      query: { q: name, limit: MOST_CANDIDATES },
      ...orgScope(org),
    })
    if (!found.available) throw new Error('The search for people is not available')
    return found.users
  },
}

export function useTeamsAdmin() {
  /** null until the list of the chosen organization was read. */
  const teams = ref<Team[] | null>(null)
  const total = ref(0)
  const page = ref(1)
  const search = ref('')
  const loading = ref(false)
  const loadFailed = ref(false)
  const request = useLatestRequest()

  async function load(org: string): Promise<void> {
    const token = request.begin()
    loading.value = true
    loadFailed.value = false
    try {
      const found = await apiClient.call('get', '/api/user-management/teams', {
        query: {
          limit: TEAMS_PER_PAGE,
          offset: (page.value - 1) * TEAMS_PER_PAGE,
          ...(search.value.trim() ? { search: search.value.trim() } : {}),
        },
        ...orgScope(org),
      })
      if (!request.isCurrent(token)) return
      const lastPage = Math.max(1, Math.ceil(found.total / TEAMS_PER_PAGE))
      if (page.value > lastPage) {
        page.value = lastPage // the last row of a page is gone; the panel reads the page that is left
        return
      }
      teams.value = found.teams
      total.value = found.total
    } catch (err) {
      if (!request.isCurrent(token)) return
      loadFailed.value = true
      logger.error('Could not list the teams', err)
    } finally {
      if (request.isCurrent(token)) loading.value = false
    }
  }

  return { teams, total, page, search, loading, loadFailed, load }
}
