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

  it('a run with a source asks for that source and no root_path (#23166)', async () => {
    fetchWithAuth.mockReset()
    fetchWithAuth.mockRejectedValue(new Error('stop here'))
    const d = deps()
    const scope = effectScope()
    const job = scope.run(() => useIndexingJob(d))!

    await job.indexCodebase()

    expect(JSON.parse(fetchWithAuth.mock.calls[0][1].body)).toEqual({ source_id: 'autobot' })
    scope.stop()
  })

  it('with no source selected nothing is sent or cleared, and the user is asked for one (#23166)', async () => {
    fetchWithAuth.mockReset()
    const d = { ...deps(), selectedSource: ref(null) }
    d.problemsReport.value = ['kept']
    const scope = effectScope()
    const job = scope.run(() => useIndexingJob(d))!

    await job.indexCodebase()

    expect(fetchWithAuth).not.toHaveBeenCalled()
    expect(d.notify).toHaveBeenCalledWith('analytics.codebase.impact.needsSource', 'warning')
    expect([d.analyzing.value, d.problemsReport.value]).toEqual([false, ['kept']])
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

  describe('a job that ended, seen by the poll', () => {
    const ended = (status: string, error?: string) => ({
      ok: true, status: 200, text: async () => '',
      json: async () => ({ has_active_job: false, status, error, source_id: 'autobot' }),
    })

    it.each([
      ['completed', undefined, 'analytics.codebase.status.indexingCompleted', 'indexingCompleted'],
      ['cancelled', undefined, 'analytics.codebase.status.indexingCancelled', 'indexingCancelled'],
      ['failed', 'disk full', 'analytics.codebase.status.indexingFailed', 'indexingFailed'],
    ] as const)('a %s job reports the %s state', async (status, error, text, state) => {
      fetchWithAuth.mockReset()
      fetchWithAuth.mockResolvedValue(ended(status, error))
      const d = deps()
      const scope = effectScope()
      const job = scope.run(() => useIndexingJob(d))!

      await job.pollJobStatus()

      expect(d.reportStatus).toHaveBeenCalledWith(text, state)
      scope.stop()
    })
  })
})
