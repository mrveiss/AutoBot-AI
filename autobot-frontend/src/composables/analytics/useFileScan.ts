// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useFileScan (#24631)
 *
 * "Scan File" of Code Intelligence: scans one file with the chosen kinds and
 * hands each kind's findings to the list the page shows for it.
 */

import { computed, ref, type Ref } from 'vue'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import type { FindingsList } from './resultExports'

export type FileScanKinds = Record<FindingsList, boolean>

interface FileScanRaw {
  status: string
  timestamp?: string
  findings?: unknown[]
  optimizations?: unknown[]
  total_findings?: number
}

export interface UseFileScanDeps {
  t: (key: string, params?: Record<string, unknown>) => string
  notify: (msg: string, type?: 'info' | 'success' | 'warning' | 'error') => void
  busy: Ref<boolean>
  fetched: Ref<FileScanKinds>
  take: (list: FindingsList, rows: unknown[], raw: FileScanRaw, file: string) => void
  fail: (list: FindingsList) => void
  /** The list's last run, of either kind, failed. A later run that succeeds ends the file scan's failure. */
  isFailed: (list: FindingsList) => boolean
}

const KINDS: readonly FindingsList[] = ['security', 'performance', 'redis']

export function useFileScan(deps: UseFileScanDeps) {
  const { t, notify } = deps
  const fileScanRunning = ref(false)
  let filePath = ''

  const endpointFor = (kind: FindingsList) =>
    useFetchEndpoint<FileScanRaw, FileScanRaw>({
      path: `/api/code-intelligence/${kind}/scan-file`,
      method: 'POST',
      body: () => ({ file_path: filePath }),
      // An answer without a count is not "no issues".
      pickData: (raw) => {
        if (raw.status !== 'success' || typeof raw.total_findings !== 'number') {
          throw new Error(`File scan answered ${raw.status} without findings`)
        }
        return raw
      },
      label: `${kind} file scan`,
    })
  const endpoints = { security: endpointFor('security'), performance: endpointFor('performance'), redis: endpointFor('redis') }

  /** One kind's findings, or `null` when its scan failed. */
  const scanKind = async (kind: FindingsList): Promise<number | null> => {
    const endpoint = endpoints[kind]
    await endpoint.load()
    const raw = endpoint.data.value
    if (endpoint.error.value || !raw) {
      deps.fail(kind)
      return null
    }
    deps.take(kind, (kind === 'redis' ? raw.optimizations : raw.findings) ?? [], raw, filePath)
    deps.fetched.value = { ...deps.fetched.value, [kind]: true }
    return raw.total_findings ?? 0
  }

  const report = (counts: (number | null)[]) => {
    if (counts.includes(null)) {
      notify(t('analytics.codebase.notify.fileScanFailed'), 'error')
      return
    }
    const count = (counts as number[]).reduce((sum, n) => sum + n, 0)
    if (count > 0) notify(t('analytics.codebase.notify.fileScanComplete', { count }), 'info')
    else notify(t('analytics.codebase.notify.fileScanNoIssues'), 'success')
  }

  const handleFileScan = async (path: string, types: FileScanKinds) => {
    if (fileScanRunning.value) return
    const chosen = KINDS.filter((kind) => types[kind])
    if (chosen.length === 0) {
      notify(t('analytics.codebase.notify.fileScanNoKinds'), 'warning')
      return
    }
    filePath = path
    KINDS.forEach((kind) => endpoints[kind].reset())
    fileScanRunning.value = true
    deps.busy.value = true
    try {
      report(await Promise.all(chosen.map(scanKind)))
    } finally {
      fileScanRunning.value = false
      deps.busy.value = false
    }
  }

  const failedKinds = () => KINDS.filter((k) => endpoints[k].error.value && deps.isFailed(k))
  const fileScanError = computed(() => failedKinds().map((k) => endpoints[k].error.value)[0] ?? '')

  /** Scans the same file again, with the kinds that failed. */
  const retryFileScan = () => {
    const failed = failedKinds()
    return handleFileScan(filePath, Object.fromEntries(KINDS.map((k) => [k, failed.includes(k)])) as FileScanKinds)
  }

  return { handleFileScan, retryFileScan, fileScanRunning, fileScanError }
}
