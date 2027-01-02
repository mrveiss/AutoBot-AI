// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #20491: the last finished results are shown, and never in place of newer ones. */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'
import { flushPromises } from '@vue/test-utils'
import apiClient from '@/utils/ApiClient'
import { useLastResults, type LastResultEntry } from '../useLastResults'
import { lastResultEntries, READ_ELSEWHERE, type CodebaseLastResultsDeps } from '../useCodebaseLastResults'

vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))

const call = vi.mocked(apiClient.call) as unknown as ReturnType<typeof vi.fn>
const COMPLETED = '2027-01-02T13:05:00Z'
const answer = (extra: Record<string, unknown> = {}) => ({
  status: 'success',
  section: 'ownership',
  completed_at: COMPLETED,
  stale: false,
  result: { value: 'stored' },
  ...extra,
})

function setup(initial: unknown = null) {
  const data = ref<unknown>(initial)
  const busy = ref(false)
  const source = ref('one')
  const entry: LastResultEntry = {
    section: 'ownership',
    current: () => data.value,
    busy: () => busy.value,
    apply: (result) => {
      data.value = result
    },
  }
  const results = effectScope().run(() => useLastResults([entry], () => source.value))!
  return { data, busy, source, results }
}

/** An answer that arrives when the test says so. */
function held() {
  let release: (value: unknown) => void = () => undefined
  call.mockReturnValueOnce(new Promise((done) => (release = done)))
  return (value: unknown) => release(value)
}

describe('useLastResults (#20491)', () => {
  beforeEach(() => {
    call.mockReset()
    call.mockResolvedValue(answer())
  })

  it('applies the stored result when the page is opened', async () => {
    const { data, results } = setup()
    await flushPromises()

    expect(call).toHaveBeenCalledWith('get', '/api/analytics/codebase/last-results/{section}', {
      path: { section: 'ownership' },
      query: { source_id: 'one' },
    })
    expect(data.value).toEqual({ value: 'stored' })
    expect(results.time('ownership')).toMatchObject({ completedAt: COMPLETED, stale: false })
  })

  it('drops the time once the section holds another result', async () => {
    const { data, results } = setup()
    await flushPromises()
    data.value = { value: 'newer' }

    expect(results.time('ownership')).toBeUndefined()
  })

  it('leaves a result that arrived after the read started', async () => {
    const release = held()
    const { data, results } = setup()
    data.value = { value: 'newer' }
    release(answer())
    await flushPromises()

    expect(data.value).toEqual({ value: 'newer' })
    expect(results.time('ownership')).toBeUndefined()
  })

  it('applies nothing while a run is going', async () => {
    const release = held()
    const { data, busy } = setup()
    busy.value = true
    release(answer())
    await flushPromises()

    expect(data.value).toBeNull()
  })

  it('applies nothing for another source than the chosen one', async () => {
    const release = held()
    call.mockResolvedValueOnce(answer({ status: 'no_data', result: undefined }))
    const { data, source } = setup()
    source.value = 'two'
    await nextTick()
    release(answer())
    await flushPromises()

    expect(data.value).toBeNull()
  })

  it('leaves the section as it is for no_data', async () => {
    call.mockResolvedValue(answer({ status: 'no_data', result: undefined }))
    const { data, results } = setup()
    await flushPromises()

    expect(data.value).toBeNull()
    expect(results.time('ownership')).toBeUndefined()
  })

  it('says that a result was too large to keep', async () => {
    call.mockResolvedValue(answer({ status: 'too_large', result: undefined }))
    const { results } = setup()
    await flushPromises()

    expect(results.time('ownership')).toMatchObject({ tooLarge: true })
  })

  it('keeps what the section holds when the read fails', async () => {
    call.mockRejectedValue(new Error('503'))
    const { data, results } = setup({ value: 'shown' })
    await flushPromises()

    expect(data.value).toEqual({ value: 'shown' })
    expect(results.time('ownership')).toMatchObject({ error: '503' })
  })
})

describe('the list of stored sections (#20491)', () => {
  it('has an entry or a named place for every AnalysisSection', () => {
    const types = resolve(dirname(fileURLToPath(import.meta.url)), '../../../types/generated/api.ts')
    const line = readFileSync(types, 'utf-8').match(/AnalysisSection: ([^;]+);/)![1]
    const sections = [...line.matchAll(/"(\w+)"/g)].map((m) => m[1])
    // Building the list reads none of the page's refs.
    const deps = { intel: {}, callGraph: {}, sourceId: () => '' } as unknown as CodebaseLastResultsDeps
    const listed = lastResultEntries(deps).map((e) => e.section)

    expect([...listed, ...Object.keys(READ_ELSEWHERE)].sort()).toEqual(sections.sort())
  })
})
