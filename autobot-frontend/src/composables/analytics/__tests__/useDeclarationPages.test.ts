// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issues #20491 and #24627: declarations are read by pages, and counted by the source's totals. */
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, ref } from 'vue'
import { loadLocaleMessages } from '@/i18n'
import apiClient from '@/utils/ApiClient'
import { useDeclarationPages } from '../useDeclarationPages'

vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))

const call = vi.mocked(apiClient.call) as unknown as ReturnType<typeof vi.fn>

// A sentence comes from the app's own instance, which starts with no texts.
beforeAll(() => loadLocaleMessages('en'))

interface Query {
  source_id: string
  declaration_type?: string
  limit: number
  offset: number
}

const rowsOf = (count: number, from: number, type: string, marker: string) =>
  Array.from({ length: count }, (_, i) => ({ type, name: `${marker}-${type}-${from + i}`, file_path: 'a.py' }))

/** A source with 500 functions and 2 classes; `marker` names the run the rows come from. */
let marker = 'one'
function answer({ declaration_type: type = 'function', limit, offset }: Query) {
  const all = type === 'function' ? 500 : 2
  const count = Math.min(limit, all - offset)
  const end = offset + count
  return {
    status: 'success',
    declarations: rowsOf(count, offset, type, marker),
    next_offset: end < all ? end : null,
    total_count: 502,
    functions: 500,
    classes: 2,
    variables: 0,
    run_marker: marker,
  }
}
const queries = () => call.mock.calls.map((args) => (args[2] as { query: Query }).query)
const serve = async (_method: string, _path: string, init: { query: Query }) => answer(init.query)

function setup() {
  const source = ref('src')
  const pages = effectScope().run(() => useDeclarationPages(() => source.value))!
  return { source, pages }
}

describe('useDeclarationPages', () => {
  beforeEach(() => {
    marker = 'one'
    call.mockReset()
    call.mockImplementation(serve)
  })

  it('makes one request on open and takes the totals from it', async () => {
    const { pages } = setup()
    await pages.load()

    expect(queries()).toEqual([{ source_id: 'src', declaration_type: 'function', offset: 0, limit: 30 }])
    expect(pages.totals.value).toEqual({ total: 502, functions: 500, classes: 2, variables: 0 })
    expect(pages.groups.function.rows).toHaveLength(30)
  })

  it('asks for the first page of a group when it is opened, and once', async () => {
    const { pages } = setup()
    await pages.load()
    await pages.toggle('class')
    await pages.toggle('class')
    await pages.toggle('class')

    expect(queries().slice(1)).toEqual([{ source_id: 'src', declaration_type: 'class', offset: 0, limit: 30 }])
  })

  it('asks for the next page, once for two clicks', async () => {
    const { pages } = setup()
    await pages.load()
    await Promise.all([pages.showMore('function'), pages.showMore('function')])

    expect(queries().slice(1)).toEqual([{ source_id: 'src', declaration_type: 'function', offset: 30, limit: 200 }])
    expect(pages.groups.function.rows).toHaveLength(230)
    expect(pages.groups.function.shown).toBe(60)
  })

  it('starts again at offset 0 when the run marker changes', async () => {
    const { pages } = setup()
    await pages.load()
    marker = 'two'
    await pages.showMore('function')

    expect(queries().at(-1)).toMatchObject({ offset: 0 })
    expect(pages.groups.function.rows).toHaveLength(30)
    expect(pages.groups.function.rows.every((row) => row.name.startsWith('two-'))).toBe(true)
  })

  it('drops an answer for a source that is no longer chosen', async () => {
    let release: (value: unknown) => void = () => undefined
    call.mockReturnValueOnce(new Promise((done) => (release = done)))
    const { pages, source } = setup()
    const pending = pages.load()
    source.value = 'other'
    release(answer({ source_id: 'src', limit: 30, offset: 0 }))
    await pending

    expect(pages.totals.value).toBeNull()
    expect(pages.groups.function.rows).toEqual([])
  })

  it('keeps the rows of a failed page and asks for that page again', async () => {
    const { pages } = setup()
    await pages.load()
    call.mockRejectedValueOnce(new Error('504'))
    await pages.showMore('function')

    expect(pages.groups.function.rows).toHaveLength(30)
    expect(pages.error.value).toContain('504')

    await pages.retry()
    expect(queries().at(-1)).toMatchObject({ offset: 30, limit: 200 })
    expect(pages.error.value).toBe('')
  })

  it('reads every page for an export', async () => {
    call.mockImplementation(async (_m: string, _p: string, init: { query: Query }) => {
      const first = init.query.offset === 0
      return { ...answer(init.query), declarations: rowsOf(1, init.query.offset, 'function', marker), next_offset: first ? 1000 : null }
    })
    const { pages } = setup()

    expect(await pages.readAll()).toHaveLength(2)
    expect(queries().map((q) => [q.offset, q.limit, q.declaration_type])).toEqual([[0, 1000, undefined], [1000, 1000, undefined]])
    expect(pages.exporting.value).toBe(false)
  })

  it('starts an export again once, and gives nothing when the rows change twice', async () => {
    let calls = 0
    const changing = (changes: number) => async (_m: string, _p: string, init: { query: Query }) => {
      calls += 1
      const moved = init.query.offset > 0 && calls <= changes * 2
      return { ...answer(init.query), run_marker: moved ? `m${calls}` : 'm', next_offset: init.query.offset ? null : 1000 }
    }
    const { pages } = setup()

    call.mockImplementation(changing(1))
    await expect(pages.readAll()).resolves.toBeDefined()
    expect(calls).toBe(4)

    calls = 0
    call.mockImplementation(changing(2))
    await expect(pages.readAll()).rejects.toThrow('changed while they were read')
  })

  it('starts again once for one action, then says that the list is changing', async () => {
    const { pages } = setup()
    await pages.toggle('class')
    await pages.load()
    let reads = 0
    call.mockImplementation(async (_m: string, _p: string, init: { query: Query }) => ({
      ...answer(init.query),
      run_marker: `moving-${(reads += 1)}`,
    }))
    await pages.load()

    expect(reads).toBeLessThanOrEqual(4)
    expect(pages.changing.value).toBe(true)

    call.mockImplementation(serve)
    await pages.retry()
    expect(pages.changing.value).toBe(false)
  })

  it('stops an export when the page is left', async () => {
    const scope = effectScope()
    const pages = scope.run(() => useDeclarationPages(() => 'src'))!
    call.mockImplementation(async (_m: string, _p: string, init: { query: Query }) => {
      scope.stop()
      return { ...answer(init.query), next_offset: 1000 }
    })

    await expect(pages.readAll()).resolves.toBeNull()
    expect(call).toHaveBeenCalledTimes(1)
  })
})
