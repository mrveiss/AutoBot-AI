// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** What the code quality page takes out of loaded and live answers (#24014). */
import { describe, expect, it } from 'vitest'
import { readHealthScore, readLiveMetric, type QualityMetric } from '../qualityReaders'

const metric: QualityMetric = { name: 'Security', category: 'security', value: 50, grade: 'D', trend: 1, weight: 0.2 }

describe('readHealthScore', () => {
  it('reads a live snapshot that comes before the first load', () => {
    const score = readHealthScore({ overall: 82, grade: 'B', breakdown: { security: 90 } })
    expect(score).toMatchObject({ status: 'ok', overall: 82, grade: 'B', breakdown: { security: 90 }, recommendations: [] })
  })

  it('keeps what is known where a loaded answer has no recommendations', () => {
    const known = readHealthScore({ overall: 70, recommendations: ['add tests'] })
    expect(readHealthScore({ overall: 75 }, known).recommendations).toEqual(['add tests'])
    expect(readHealthScore({ overall: 75 }).recommendations).toEqual([])
  })

  it('drops values of another kind', () => {
    const score = readHealthScore({
      breakdown: { security: 90, reliability: '80', testability: null },
      recommendations: ['add tests', 3, { text: 'x' }],
    })
    expect(score.breakdown).toEqual({ security: 90 })
    expect(score.recommendations).toEqual(['add tests'])
  })
})

describe('readLiveMetric', () => {
  it('changes value, grade and trend, and nothing else', () => {
    const live = readLiveMetric({ value: 60, grade: 'C', trend: null, name: 'other', weight: 9 }, metric)
    expect(live).toEqual({ ...metric, value: 60, grade: 'C' })
  })
})
