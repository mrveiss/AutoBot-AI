// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// `error` is about the trace list: the page hides an empty list behind it. Spans that did not load
// are reported in the open row, so they leave it alone (#14778).

import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'

const rawRequest = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ slmApiClient: { rawRequest: (...args: unknown[]) => rawRequest(...args) } }))

import { usePerformanceMonitoring } from './usePerformanceMonitoring'

function setup() {
  let monitoring!: ReturnType<typeof usePerformanceMonitoring>
  mount(defineComponent({
    setup() {
      monitoring = usePerformanceMonitoring()
      return () => h('div')
    },
  }))
  return monitoring
}

describe('usePerformanceMonitoring trace errors (#14778)', () => {
  it('answers null for spans that did not load, and leaves the list error alone', async () => {
    rawRequest.mockRejectedValue(new Error('HTTP 503'))
    const { fetchTraceDetail, error } = setup()
    expect(await fetchTraceDetail('t1')).toBeNull()
    expect(rawRequest).toHaveBeenCalledTimes(1)
    expect(error.value).toBeNull()
  })

  it('reports a trace list that did not load', async () => {
    rawRequest.mockRejectedValue(new Error('HTTP 503'))
    const { fetchTraces, error } = setup()
    await fetchTraces({ hours: 1, page: 1, per_page: 50 })
    expect(error.value).toBe('HTTP 503')
  })

  it('keeps the newest list when an older request answers last', async () => {
    const reply = (total: number) => ({ ok: true, status: 200, json: async () => ({ traces: [], total }) })
    let answerOlder!: (value: unknown) => void
    rawRequest.mockReset()
      .mockReturnValueOnce(new Promise((resolve) => { answerOlder = resolve }))
      .mockResolvedValue(reply(7))
    const { fetchTraces, traceTotal } = setup()
    const older = fetchTraces({ hours: 1 })
    await fetchTraces({ hours: 24 })
    answerOlder(reply(99))
    await older
    expect(traceTotal.value).toBe(7)
  })

  it('ignores a list request that fails after a newer one succeeded', async () => {
    let failOlder!: (err: Error) => void
    rawRequest.mockReset()
      .mockReturnValueOnce(new Promise((_, reject) => { failOlder = reject }))
      .mockResolvedValue({ ok: true, status: 200, json: async () => ({ traces: [], total: 7 }) })
    const { fetchTraces, error, loading, traceTotal } = setup()
    const older = fetchTraces({ hours: 1 })
    await fetchTraces({ hours: 24 })
    failOlder(new Error('HTTP 503'))
    await older
    expect(error.value).toBeNull()
    expect(loading.value).toBe(false)
    expect(traceTotal.value).toBe(7)
  })
})
