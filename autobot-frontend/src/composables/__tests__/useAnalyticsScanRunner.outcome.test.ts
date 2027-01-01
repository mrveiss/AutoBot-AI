// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #23180: a scan whose load resolves a failure is failed, an aborted one is not completed.
import { describe, it, expect } from 'vitest'
import type { ApiResourceOutcome } from '../useApiResource'
import { useAnalyticsScanRunner } from '../useAnalyticsScanRunner'

const scan = (id: string, outcome?: ApiResourceOutcome) => ({ id, label: id, run: async () => outcome })

describe('useAnalyticsScanRunner load outcomes (#23180)', () => {
  it('fails a failed load, skips an aborted one and completes the rest', async () => {
    const runner = useAnalyticsScanRunner()
    await runner.runAll([
      scan('failed', { ok: false, aborted: false, error: new Error('502 from the server') }),
      scan('aborted', { ok: false, aborted: true, error: null }),
      scan('loaded', { ok: true }),
      scan('silent'),
    ])
    expect(runner.results.value.map((r) => r.status)).toEqual(['failed', 'skipped', 'completed', 'completed'])
    expect(runner.results.value[0].error).toBe('502 from the server')
    expect(runner.failedCount.value).toBe(1)
    expect(runner.completedCount.value).toBe(2)
  })
})
