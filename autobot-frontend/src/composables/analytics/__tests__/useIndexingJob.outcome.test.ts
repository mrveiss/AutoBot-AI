// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Indexing outcomes are written through the state owner, so the progress icon never depends on
 * the status text (#23115).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { effectScope, ref } from 'vue'
import { useIndexingJob, type UseIndexingJobDeps } from '../useIndexingJob'

const { fetchWithAuth, getServiceUrl } = vi.hoisted(() => ({ fetchWithAuth: vi.fn(), getServiceUrl: vi.fn() }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl } }))

beforeEach(() => {
  getServiceUrl.mockResolvedValue('http://backend')
})

function deps(): UseIndexingJobDeps {
  return {
    rootPath: ref('/repo'), analyzing: ref(false), progressPercent: ref(0), progressStatus: ref(''),
    reportStatus: vi.fn(), selectedSource: ref({ id: 'autobot' }),
    withSourceId: (url: string) => `${url}?source_id=autobot`, sourceKey: () => 'source_id=autobot',
    notify: vi.fn(), t: (key: string) => key, problemsReport: ref([]), codebaseStats: ref(null),
    declarationAnalysis: ref([]), duplicateAnalysis: ref([]), hardcodeAnalysis: ref([]), chartData: ref(null),
    runState: { loadRunState: vi.fn(async () => {}), run: ref(null), readFailed: ref(false) },
    showKnowledgeBaseOptIn: ref(false), onIndexComplete: vi.fn(async () => {}), storageKeyPath: 'k',
  } as unknown as UseIndexingJobDeps
}

describe('useIndexingJob outcome state (#23115)', () => {
  it('an indexing run that fails to start reports the indexingFailed state', async () => {
    fetchWithAuth.mockRejectedValue(new Error('boom'))
    const d = deps()
    const scope = effectScope()
    const job = scope.run(() => useIndexingJob(d))!

    await job.indexCodebase()

    expect(d.reportStatus).toHaveBeenCalledWith('analytics.codebase.status.indexingFailedToStart', 'indexingFailed')
    scope.stop()
  })

  it('cancelling with no active job reports no outcome', async () => {
    const d = deps()
    const scope = effectScope()
    const job = scope.run(() => useIndexingJob(d))!

    await job.cancelIndexingJob()

    expect(d.reportStatus).not.toHaveBeenCalled()
    scope.stop()
  })
})
