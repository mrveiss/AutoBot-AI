// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// The trace list on the kit table (#14778): a button opens the spans of a trace, and an answer that
// arrives late is not shown under another trace.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import TracingView from './TracingView.vue'

const trace = (id: string) => ({
  trace_id: id, name: `request ${id}`, source_node_id: null, status: 'ok', duration_ms: 20, span_count: 1,
  created_at: '2026-12-01T00:00:00Z',
})
const detail = (id: string) => ({
  ...trace(id),
  spans: [{ span_id: `s-${id}`, parent_span_id: null, name: `span of ${id}`, service_name: 'api', status: 'ok', duration_ms: 20 }],
})
const traces = ref([trace('a'), trace('b')])
const error = ref<string | null>(null)
const fetchTraceDetail = vi.fn()

vi.mock('@/composables/usePerformanceMonitoring', () => ({
  usePerformanceMonitoring: () => ({
    traces, traceTotal: ref(2), loading: ref(false), error, fetchTraces: vi.fn().mockResolvedValue(undefined), fetchTraceDetail,
  }),
}))

const T = en.performance.tracingView
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const show = () => mount(TracingView, { global: { plugins: [i18n] } })
const opener = (w: ReturnType<typeof show>, id: string) => w.find(`button[aria-label^="Spans of request ${id}, "]`)

describe('TracingView trace list (#14778)', () => {
  beforeEach(() => {
    traces.value = [trace('a'), trace('b')]
    error.value = null
    fetchTraceDetail.mockReset()
  })

  it('opens the spans of a trace with a button, and closes them again', async () => {
    fetchTraceDetail.mockImplementation((id: string) => Promise.resolve(detail(id)))
    const w = show()
    expect(opener(w, 'a').attributes('aria-expanded')).toBe('false')
    await opener(w, 'a').trigger('click')
    await flushPromises()
    expect(fetchTraceDetail).toHaveBeenCalledTimes(1)
    expect(opener(w, 'a').attributes('aria-expanded')).toBe('true')
    expect(w.text()).toContain('span of a')

    await opener(w, 'a').trigger('click')
    expect(w.text()).not.toContain('span of a')
  })

  it('does not show a late answer under the trace opened after it', async () => {
    const answers: Record<string, () => void> = {}
    fetchTraceDetail.mockImplementation((id: string) => new Promise((resolve) => { answers[id] = () => resolve(detail(id)) }))
    const w = show()
    await opener(w, 'a').trigger('click')
    await opener(w, 'b').trigger('click')
    answers.a()
    await flushPromises()
    expect(w.text()).not.toContain('span of a')
    expect(w.text()).toContain(T.loadingSpanDetails)

    answers.b()
    await flushPromises()
    expect(w.text()).toContain('span of b')
  })

  it('tells no traces from traces that did not load', () => {
    traces.value = []
    expect(show().text()).toContain(T.noTracesFoundFor)
    error.value = 'HTTP 503'
    const failed = show()
    expect(failed.text()).toContain('HTTP 503')
    expect(failed.text()).not.toContain(T.noTracesFoundFor)
  })
})
