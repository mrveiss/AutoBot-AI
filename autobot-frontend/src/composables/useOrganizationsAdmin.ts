// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The organizations of this AutoBot, for a platform admin (#22216). */
import { reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { httpErrorText, isHttpError } from '@autobot/ui'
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
  activate: (id: string) =>
    apiClient.call('post', '/api/user-management/organizations/{org_id}/activate', { path: { org_id: id } }),
  /** The normal delete only: `hard_delete` is never sent. */
  remove: (id: string) => apiClient.call('delete', '/api/user-management/organizations/{org_id}', { path: { org_id: id } }),
}

const CHANGES = {
  activate: { send: organizationsApi.activate, done: 'activated', failed: 'activateFailed', unknown: 'activateUnknown' },
  deactivate: { send: organizationsApi.deactivate, done: 'deactivated', failed: 'deactivateFailed', unknown: 'deactivateUnknown' },
  delete: { send: organizationsApi.remove, done: 'deleted', failed: 'deleteFailed', unknown: 'deleteUnknown' },
} as const
export type OrganizationChange = keyof typeof CHANGES
/** No final answer: the change may be stored or not, or only in part, and repeating the request settles it. */
export interface UnfinishedChange {
  organization: Organization
  change: OrganizationChange
  message: string
}

/** 4xx that does not say "no": the session ended (the client goes to the login page), timed out, too many requests. */
const NOT_A_REFUSAL = [401, 408, 429]

function isFinalRefusal(err: unknown): boolean {
  return isHttpError(err) && err.status >= 400 && err.status < 500 && !NOT_A_REFUSAL.includes(err.status)
}

/**
 * Activating, deactivating and deleting, and what came of it. The view holds it, not the panel: a tab that is not shown is
 * unmounted, and an answer or an offer to repeat must outlive that.
 */
export function useOrganizationChanges() {
  const { t } = useI18n()
  const busy = ref(false)
  const failure = ref('')
  const done = ref('')
  /** At most one for each organization and change. */
  const unfinished = ref<UnfinishedChange[]>([])
  /** Counts the answers, so that the list on screen is read again. */
  const settled = ref(0)

  /** Takes back the offer for one change, or without a change every offer for the organization. */
  function withdraw(id: string, change?: OrganizationChange): void {
    unfinished.value = unfinished.value.filter(
      (offer) => offer.organization.id !== id || (change !== undefined && offer.change !== change),
    )
  }

  function failed(organization: Organization, change: OrganizationChange, err: unknown): void {
    const { id, name } = organization
    const text = httpErrorText(err, t(`adminUsers.organizations.${CHANGES[change].failed}`, { name }))
    if (isFinalRefusal(err)) {
      failure.value = text
      withdraw(id, change)
      return
    }
    // Only a 503 with the server's own reason says what became of it; after anything else that is not known.
    const reason = isHttpError(err) && err.status === 503 ? err.detail : null
    const outcome = reason || t(`adminUsers.organizations.${CHANGES[change].unknown}`, { name })
    const offer = { organization, change, message: outcome }
    const at = unfinished.value.findIndex((other) => other.organization.id === id && other.change === change)
    if (at < 0) {
      unfinished.value = [...unfinished.value, offer]
      return
    }
    if (reason) unfinished.value[at] = offer
    // How this repeat ended, unless the offer says just that.
    failure.value = outcome === unfinished.value[at].message ? '' : outcome
  }

  async function apply(organization: Organization, change: OrganizationChange): Promise<void> {
    const { id, name } = organization
    busy.value = true
    failure.value = done.value = ''
    try {
      await CHANGES[change].send(id)
      done.value = t(`adminUsers.organizations.${CHANGES[change].done}`, { name })
      withdraw(id, change === 'delete' ? undefined : change) // nothing is left to repeat for a deleted one
    } catch (err) {
      logger.error(`Could not ${change} the organization`, err)
      failed(organization, change, err)
    } finally {
      busy.value = false
      settled.value += 1
    }
  }

  return reactive({ busy, failure, done, unfinished, settled, apply })
}

export type OrganizationChanges = ReturnType<typeof useOrganizationChanges>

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
