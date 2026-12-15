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
/** The stable `detail.code` values of the restore 409 (backend: `RESTORE_RUNNING_CODE` / `RESTORE_FINISHED_CODE`). */
export const RESTORE_RUNNING_CODE = 'WORKFLOW_RESTORE_RUNNING'
export const RESTORE_FINISHED_CODE = 'WORKFLOW_RESTORE_FINISHED'

function refusalCode(err: { details: Record<string, unknown> | null }): string | undefined {
  const detail = err.details?.detail as { code?: unknown } | string | null | undefined
  return typeof detail === 'object' && detail !== null && typeof detail.code === 'string' ? detail.code : undefined
}

/** Map a failed call to a translatable key: known status / `detail.code` first, then a generic one. */
export function versionErrorKey(err: unknown): string {
  if (!isHttpError(err)) return `${ERR}generic`
  if (err.status === 403) return `${ERR}forbidden`
  if (err.status === 404) return `${ERR}notFound`
  if (err.status === 503) return `${ERR}unavailable`
  if (err.status === 409) {
    const code = refusalCode(err)
    if (code === RESTORE_RUNNING_CODE) return `${ERR}running`
    return code === RESTORE_FINISHED_CODE ? `${ERR}finished` : `${ERR}generic`
  }
  return `${ERR}generic`
}

export function useWorkflowVersions() {
  const versions = ref<WorkflowVersionSummary[]>([])
  const total = ref(0)
  const restorable = ref(true)
  const diff = ref<WorkflowVersionDiff | null>(null)
  const loading = ref(false)
  const busy = ref(false)
  const errorKey = ref<string | null>(null)

  // Bumped whenever the selection changes: a request that finishes after that is obsolete and
  // must not write its rows, error or loading state over the newly selected workflow's (#20711).
  let generation = 0
  // The error key of a coded 409 refusal, kept for the selection: a list response that was already
  // in flight must not re-enable Restore or wipe the hint (#20711).
  let refusalKey: string | null = null

  async function guarded<T>(flag: { value: boolean }, label: string, run: () => Promise<T>): Promise<T | null> {
    const mine = generation
    flag.value = true
    errorKey.value = null
    try {
      return await run()
    } catch (err) {
      if (mine === generation) errorKey.value = versionErrorKey(err)
      logger.error(`Workflow versions: ${label} failed`, err)
      return null
    } finally {
      if (mine === generation) flag.value = false
    }
  }

  /** Load a page of versions; `offset > 0` appends the next page to the rows already shown. */
  async function loadVersions(workflowId: string, offset = 0): Promise<boolean> {
    const mine = generation
    const res = await guarded(loading, 'list', () =>
      apiClient.call('get', '/api/workflow-automation/workflow_versions/{workflow_id}', {
        path: { workflow_id: workflowId },
        query: { limit: VERSION_PAGE_SIZE, offset },
      }),
    )
    if (mine !== generation) return false
    if (!res) {
      if (offset === 0) {
        versions.value = [] // a failed Load more keeps the rows and total already shown
        total.value = 0
        restorable.value = true
      }
      return false
    }
    // The history changed since the first page (a version was added or removed): offsets no longer
    // line up, so start over from the newest instead of stalling on a short page.
    if (offset > 0 && res.total !== total.value) return loadVersions(workflowId, 0)
    const shown = new Set(versions.value.map((v) => v.version))
    versions.value = offset > 0 ? [...versions.value, ...res.versions.filter((v) => !shown.has(v.version))] : res.versions
    total.value = res.total
    restorable.value = res.restorable && refusalKey === null
    if (refusalKey) errorKey.value = refusalKey
    return true
  }

  async function loadDiff(workflowId: string, fromVersion: number, toVersion: number): Promise<boolean> {
    const mine = generation
    diff.value = null
    const res = await guarded(busy, 'diff', () =>
      apiClient.call('get', '/api/workflow-automation/workflow_versions/{workflow_id}/diff', {
        path: { workflow_id: workflowId },
        query: { from_version: fromVersion, to_version: toVersion },
      }),
    )
    if (mine !== generation) return false
    diff.value = res
    return res !== null
  }

  /** Restore a version (admin only). Resolves the new version number, or null on failure. */
  async function restoreVersion(workflowId: string, version: number): Promise<number | null> {
    const mine = generation
    const res = await guarded(busy, 'restore', () =>
      apiClient.call('post', '/api/workflow-automation/workflow_versions/{workflow_id}/restore/{version}', {
        path: { workflow_id: workflowId, version },
      }),
    )
    if (res) return res.new_version // the restore happened on the server whichever workflow is shown now
    // A coded 409 is the backend saying the workflow can no longer be restored: stop offering it.
    if (mine === generation && (errorKey.value === `${ERR}running` || errorKey.value === `${ERR}finished`)) {
      refusalKey = errorKey.value
      restorable.value = false
    }
    return null
  }

  function reset(): void {
    generation += 1 // obsolete every request still in flight
    refusalKey = null
    restorable.value = true
    loading.value = false
    busy.value = false
    versions.value = []
    total.value = 0
    diff.value = null
    errorKey.value = null
  }

  return { versions, total, restorable, diff, loading, busy, errorKey, loadVersions, loadDiff, restoreVersion, reset }
}
