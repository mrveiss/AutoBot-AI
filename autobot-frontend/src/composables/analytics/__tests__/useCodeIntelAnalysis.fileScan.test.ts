// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24631: "Scan File" runs the chosen kinds and fills the lists the page shows. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref, computed } from 'vue'

const fetchWithAuth = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: (...a: unknown[]) => fetchWithAuth(...a) }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: async () => 'http://backend' } }))

import { useCodeIntelAnalysis } from '../useCodeIntelAnalysis'

const all = { security: true, performance: true, redis: true }
const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body })
const row = { severity: 'high', file_path: 'a.py', line_start: 3, description: 'd' }

/** Answers each scan-file route with `total` findings; every other read with no data. */
function answer(total: number | undefined, failing = '') {
  fetchWithAuth.mockImplementation(async (url: string) => {
    if (!url.includes('/scan-file')) return ok({ status: 'no_data' })
    if (failing && url.includes(`/${failing}/`)) return { ok: false, status: 500, json: async () => ({}) }
    const rows = total ? [row] : []
    return ok({ status: 'success', total_findings: total, findings: rows, optimizations: rows })
  })
}

const scanCalls = () => fetchWithAuth.mock.calls.map((c) => String(c[0])).filter((u) => u.includes('/scan-file'))

function setup() {
  const notify = vi.fn()
  const deps = {
    rootPath: ref('/src'),
    sourceIdParam: computed(() => ''),
    sourceIdQuery: computed(() => ({})),
    withSourceId: (url: string) => `${url}${url.includes('?') ? '&' : '?'}source_id=s1`,
    analyzing: ref(false),
    t: (key: string) => key,
    showToast: vi.fn(),
    notify,
  }
  return { notify, analysis: useCodeIntelAnalysis(deps) }
}

describe('handleFileScan (#24631)', () => {
  beforeEach(() => { fetchWithAuth.mockReset() })

  it('scans only the chosen kinds and lists their findings', async () => {
    answer(1)
    const { analysis } = setup()
    await analysis.handleFileScan('a.py', { security: true, performance: false, redis: true })
    expect(scanCalls()).toEqual([
      'http://backend/api/code-intelligence/security/scan-file',
      'http://backend/api/code-intelligence/redis/scan-file',
    ])
    expect(analysis.codeIntelSecurityFindings.value).toHaveLength(1)
    expect(analysis.codeIntelRedisFindings.value).toHaveLength(1)
    expect(analysis.codeIntelPerformanceFindings.value).toHaveLength(0)
    expect(analysis.codeIntelTotalFindings.value).toBe(2)
  })

  it('reports no issues only when every chosen kind counted zero', async () => {
    answer(0)
    const { notify, analysis } = setup()
    await analysis.handleFileScan('a.py', all)
    expect(notify).toHaveBeenCalledWith('analytics.codebase.notify.fileScanNoIssues', 'success')
  })

  it.each([
    ['one kind failed', 0, 'performance'],
    ['the count is missing', undefined, ''],
  ])('never reports no issues when %s', async (_name, total, failing) => {
    answer(total, failing)
    const { notify, analysis } = setup()
    await analysis.handleFileScan('a.py', all)
    expect(notify).toHaveBeenCalledWith('analytics.codebase.notify.fileScanFailed', 'error')
    expect(notify).not.toHaveBeenCalledWith('analytics.codebase.notify.fileScanNoIssues', 'success')
    expect(analysis.fileScanError.value).not.toBe('')
  })

  it('says so when no kind is chosen', async () => {
    const { notify, analysis } = setup()
    await analysis.handleFileScan('a.py', { security: false, performance: false, redis: false })
    expect(notify).toHaveBeenCalledWith('analytics.codebase.notify.fileScanNoKinds', 'warning')
    expect(scanCalls()).toEqual([])
  })

  it('names the file its findings are of, in the page state and in the export', async () => {
    answer(1)
    const { analysis } = setup()
    await analysis.handleFileScan('a.py', { security: true, performance: false, redis: false })
    expect(analysis.codeIntelFileScopes.value).toEqual({ security: 'a.py' })
    expect(analysis.intelligenceScoresExport.value?.findings[0]).toMatchObject({ list: 'security', file: 'a.py' })
  })

  it('retries the scan that failed, on the same file, and drops the failure once it succeeds', async () => {
    answer(1, 'performance')
    const { analysis } = setup()
    await analysis.handleFileScan('a.py', all)
    answer(1)
    fetchWithAuth.mockClear()
    await analysis.retryCodeIntelligence()
    expect(scanCalls()).toEqual(['http://backend/api/code-intelligence/performance/scan-file'])
    expect(analysis.fileScanError.value).toBe('')
  })
})
