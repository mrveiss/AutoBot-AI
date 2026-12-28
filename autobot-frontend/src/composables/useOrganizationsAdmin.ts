// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The organizations of this AutoBot, for a platform admin (#22216). */
import { ref } from 'vue'
import { useLatestRequest } from '@/composables/useLatestRequest'
import type { components } from '@/types/generated/api'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

type Schemas = components['schemas']
export type Organization = Schemas['OrganizationResponse']
export type OrganizationStats = Schemas['OrganizationStatsResponse']

export interface OrganizationValues {
  name: string
  description: string
  /** null: no limit. */
  maxUsers: number | null
}

export const ORGANIZATIONS_PER_PAGE = 20
/** How the server writes "no limit" (`max_users`). */
const NO_LIMIT = -1
/** The most rows that the server returns at once. */
const MOST_ROWS = 1000

const logger = createLogger('useOrganizationsAdmin')

export function userLimit(organization: Organization): number | null {
  return organization.max_users === NO_LIMIT ? null : organization.max_users
}

function toBody(values: OrganizationValues) {
  return { name: values.name, description: values.description, max_users: values.maxUsers ?? NO_LIMIT }
}

export const organizationsApi = {
  /** The active organizations, to choose one from. */
  choices: async (): Promise<Organization[]> =>
    (await apiClient.call('get', '/api/user-management/organizations', { query: { limit: MOST_ROWS } })).organizations,
  read: (id: string) => apiClient.call('get', '/api/user-management/organizations/{org_id}', { path: { org_id: id } }),
  stats: (id: string) =>
    apiClient.call('get', '/api/user-management/organizations/{org_id}/stats', { path: { org_id: id } }),
  /** Without a short name the server makes one from the name. */
  create: (values: OrganizationValues, slug: string) =>
    apiClient.call('post', '/api/user-management/organizations', { body: { ...toBody(values), slug: slug || null } }),
  update: (id: string, values: OrganizationValues) =>
    apiClient.call('patch', '/api/user-management/organizations/{org_id}', { path: { org_id: id }, body: toBody(values) }),
  deactivate: (id: string) =>
    apiClient.call('post', '/api/user-management/organizations/{org_id}/deactivate', { path: { org_id: id } }),
}

export function useOrganizationsAdmin() {
  /** null until the list was read. */
  const organizations = ref<Organization[] | null>(null)
  const total = ref(0)
  const page = ref(1)
  const search = ref('')
  const includeInactive = ref(false)
  const loading = ref(false)
  const loadFailed = ref(false)
  const request = useLatestRequest()

  async function load(): Promise<void> {
    const token = request.begin()
    loading.value = true
    loadFailed.value = false
    try {
      const found = await apiClient.call('get', '/api/user-management/organizations', {
        query: {
          limit: ORGANIZATIONS_PER_PAGE,
          offset: (page.value - 1) * ORGANIZATIONS_PER_PAGE,
          include_inactive: includeInactive.value,
          ...(search.value.trim() ? { search: search.value.trim() } : {}),
        },
      })
      if (!request.isCurrent(token)) return
      const lastPage = Math.max(1, Math.ceil(found.total / ORGANIZATIONS_PER_PAGE))
      if (page.value > lastPage) {
        page.value = lastPage // the last row of a page is gone; the panel reads the page that is left
        return
      }
      organizations.value = found.organizations
      total.value = found.total
    } catch (err) {
      if (!request.isCurrent(token)) return
      loadFailed.value = true
      logger.error('Could not list the organizations', err)
    } finally {
      if (request.isCurrent(token)) loading.value = false
    }
  }

  return { organizations, total, page, search, includeInactive, loading, loadFailed, load }
}
