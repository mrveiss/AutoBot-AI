// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Workflow version history (#20711): list, diff and restore a workflow's saved versions through
 * the typed `apiClient.call` against the generated contract. A failure rejects into `errorKey`
 * (an i18n key under `workflow.versions.errors`), never into an empty list.
 */
import { ref } from 'vue'
import { isHttpError } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import type { components } from '@/types/generated/api'

const logger = createLogger('WorkflowVersions')

export type WorkflowVersionSummary = components['schemas']['WorkflowVersionSummary']
export type WorkflowVersionDiff = components['schemas']['WorkflowVersionDiffResponse']

/** Page size for the version list (the backend lists newest first). */
export const VERSION_PAGE_SIZE = 50

const ERR = 'workflow.versions.errors.'
/** The backend refuses a restore with a 409 whose detail names the run state. */
const RUN_ACTIVE_DETAIL = /started a run|run is (running|in_progress|paused|waiting)/i

/** Map a failed call to a translatable key: known status/detail codes first, then a generic one. */
export function versionErrorKey(err: unknown): string {
  if (!isHttpError(err)) return `${ERR}generic`
  if (err.status === 403) return `${ERR}forbidden`
  if (err.status === 404) return `${ERR}notFound`
  if (err.status === 503) return `${ERR}unavailable`
  if (err.status === 409) {
    return RUN_ACTIVE_DETAIL.test(err.detail ?? '') ? `${ERR}running` : `${ERR}finished`
  }
  return `${ERR}generic`
}

export function useWorkflowVersions() {
  const versions = ref<WorkflowVersionSummary[]>([])
  const total = ref(0)
  const diff = ref<WorkflowVersionDiff | null>(null)
  const loading = ref(false)
  const busy = ref(false)
  const errorKey = ref<string | null>(null)

  async function guarded<T>(flag: { value: boolean }, label: string, run: () => Promise<T>): Promise<T | null> {
    flag.value = true
    errorKey.value = null
    try {
      return await run()
    } catch (err) {
      errorKey.value = versionErrorKey(err)
      logger.error(`Workflow versions: ${label} failed`, err)
      return null
    } finally {
      flag.value = false
    }
  }

  async function loadVersions(workflowId: string, offset = 0): Promise<boolean> {
    const res = await guarded(loading, 'list', () =>
      apiClient.call('get', '/api/workflow-automation/workflow_versions/{workflow_id}', {
        path: { workflow_id: workflowId },
        query: { limit: VERSION_PAGE_SIZE, offset },
      }),
    )
    if (!res) {
      versions.value = []
      total.value = 0
      return false
    }
    versions.value = res.versions
    total.value = res.total
    return true
  }

  async function loadDiff(workflowId: string, fromVersion: number, toVersion: number): Promise<boolean> {
    diff.value = null
    const res = await guarded(busy, 'diff', () =>
      apiClient.call('get', '/api/workflow-automation/workflow_versions/{workflow_id}/diff', {
        path: { workflow_id: workflowId },
        query: { from_version: fromVersion, to_version: toVersion },
      }),
    )
    diff.value = res
    return res !== null
  }

  /** Restore a version (admin only). Resolves the new version number, or null on failure. */
  async function restoreVersion(workflowId: string, version: number): Promise<number | null> {
    const res = await guarded(busy, 'restore', () =>
      apiClient.call('post', '/api/workflow-automation/workflow_versions/{workflow_id}/restore/{version}', {
        path: { workflow_id: workflowId, version },
      }),
    )
    return res ? res.new_version : null
  }

  function reset(): void {
    versions.value = []
    total.value = 0
    diff.value = null
    errorKey.value = null
  }

  return { versions, total, diff, loading, busy, errorKey, loadVersions, loadDiff, restoreVersion, reset }
}
