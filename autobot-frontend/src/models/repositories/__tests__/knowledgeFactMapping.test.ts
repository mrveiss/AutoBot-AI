// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { describe, it, expect, vi } from 'vitest'
import type { KnowledgeEntriesResponse } from '@/types/api-contract'
import {
  DEFAULT_FACT_CATEGORY,
  DEFAULT_FACT_TYPE,
  ENTRIES_MAX_PAGES,
  ENTRIES_PAGE_SIZE,
  collectAllEntries,
  factToDocument,
} from '../knowledgeFactMapping'

const base = { key: 'fact:1', content: 'body' }

describe('factToDocument', () => {
  it('parses a valid created_at', () => {
    const doc = factToDocument('1', { ...base, created_at: '2026-01-02T00:00:00Z' })
    expect(doc.createdAt.toISOString()).toBe('2026-01-02T00:00:00.000Z')
  })

  it('falls back to the epoch for a missing or unparsable created_at, never Invalid Date', () => {
    for (const created_at of [undefined, 'not-a-date']) {
      const doc = factToDocument('1', { ...base, created_at })
      expect(Number.isNaN(doc.createdAt.getTime())).toBe(false)
      expect(doc.createdAt.getTime()).toBe(0)
      expect(doc.updatedAt.getTime()).toBe(0)
    }
  })

  it('keeps only string tags', () => {
    const doc = factToDocument('1', { ...base, metadata: { tags: ['a', 1, null, 'b', { x: 1 }] } })
    expect(doc.tags).toEqual(['a', 'b'])
  })

  it('defaults tags to [] when not an array', () => {
    expect(factToDocument('1', { ...base, metadata: { tags: 'a' } }).tags).toEqual([])
  })

  it('reads type and category from the backend like the list rows do (#21796)', () => {
    const doc = factToDocument('1', { ...base, metadata: { type: 'webpage', category: 'Systems' } })
    expect(doc.type).toBe('webpage')
    expect(doc.category).toBe('Systems')
    expect(doc.metadata?.factType).toBe('webpage')
  })

  it('falls back to the default for a fact type that is not a document class', () => {
    const doc = factToDocument('1', { ...base, metadata: { type: 'man_page' } })
    expect(doc.type).toBe(DEFAULT_FACT_TYPE)
    expect(doc.metadata?.factType).toBe('man_page')
  })

  it('falls back to the list rows defaults when type or category is absent or not a string', () => {
    for (const metadata of [undefined, {}, { type: 7, category: null }]) {
      const doc = factToDocument('1', { ...base, metadata })
      expect(doc.type).toBe(DEFAULT_FACT_TYPE)
      expect(doc.category).toBe(DEFAULT_FACT_CATEGORY)
      expect(doc.metadata?.factType).toBeUndefined()
    }
  })
})

// Specs for the cursor walk behind getAllEntries (#22361, refs #17530, #22336).
describe('collectAllEntries', () => {
  const row = (id: string, content = id) => ({
    id,
    title: id,
    content,
    source: 's',
    category: 'c',
    type: 'document',
  })
  const page = (
    ids: Array<string | [string, string]>,
    next_cursor: string,
    has_more: boolean,
  ): KnowledgeEntriesResponse => ({
    entries: ids.map((i) => (Array.isArray(i) ? row(i[0], i[1]) : row(i))),
    next_cursor,
    count: ids.length,
    has_more,
  })

  it('follows next_cursor from 0 until has_more is false', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page(['a', 'b'], 'c1', true))
      .mockResolvedValueOnce(page(['c'], 'c2', true))
      .mockResolvedValueOnce(page(['d'], '', false))
    const result = await collectAllEntries(fetchPage)
    expect(fetchPage.mock.calls).toEqual([
      [{ limit: ENTRIES_PAGE_SIZE, cursor: '0' }],
      [{ limit: ENTRIES_PAGE_SIZE, cursor: 'c1' }],
      [{ limit: ENTRIES_PAGE_SIZE, cursor: 'c2' }],
    ])
    expect(result.entries.map((e) => e.id)).toEqual(['a', 'b', 'c', 'd'])
    expect(result.truncated).toBe(false)
  })

  it('keeps one row per id and the last read wins across pages', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page([['x', 'old'], 'y'], 'c1', true))
      .mockResolvedValueOnce(page([['x', 'new'], 'z'], '', false))
    const { entries } = await collectAllEntries(fetchPage)
    expect(entries.map((e) => e.id)).toEqual(['x', 'y', 'z'])
    expect(entries.find((e) => e.id === 'x')?.content).toBe('new')
  })

  it('stops at ENTRIES_MAX_PAGES and reports truncated when the server never ends', async () => {
    let n = 0
    const fetchPage = vi.fn(async () => page([`id${n}`], `cur${++n}`, true))
    const result = await collectAllEntries(fetchPage)
    expect(fetchPage).toHaveBeenCalledTimes(ENTRIES_MAX_PAGES)
    expect(result.truncated).toBe(true)
    expect(result.entries).toHaveLength(ENTRIES_MAX_PAGES)
  })

  it('is not truncated when the last allowed page reports has_more false', async () => {
    let n = 0
    const fetchPage = vi.fn(async () => {
      const last = n === ENTRIES_MAX_PAGES - 1
      return page([`id${n}`], last ? '' : `cur${++n}`, !last)
    })
    const result = await collectAllEntries(fetchPage)
    expect(fetchPage).toHaveBeenCalledTimes(ENTRIES_MAX_PAGES)
    expect(result.truncated).toBe(false)
  })

  it('returns no entries and one fetch for an empty first page', async () => {
    const fetchPage = vi.fn().mockResolvedValue(page([], '', false))
    expect(await collectAllEntries(fetchPage)).toEqual({ entries: [], truncated: false })
    expect(fetchPage).toHaveBeenCalledTimes(1)
  })

  it('treats a missing entries field as an empty page', async () => {
    const fetchPage = vi.fn().mockResolvedValue({ next_cursor: '', count: 0, has_more: false })
    expect(await collectAllEntries(fetchPage)).toEqual({ entries: [], truncated: false })
  })

  it('stops and reports truncated when the server repeats the cursor it was given', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page(['a'], 'c1', true))
      .mockResolvedValueOnce(page(['b'], 'c1', true))
    const result = await collectAllEntries(fetchPage)
    expect(fetchPage).toHaveBeenCalledTimes(2)
    expect(result.entries.map((e) => e.id)).toEqual(['a', 'b'])
    expect(result.truncated).toBe(true)
  })

  it('is not truncated when the server repeats the cursor but has_more is false', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page(['a'], 'c1', true))
      .mockResolvedValueOnce(page(['b'], 'c1', false))
    const result = await collectAllEntries(fetchPage)
    expect(fetchPage).toHaveBeenCalledTimes(2)
    expect(result.truncated).toBe(false)
  })

  it('stops and reports truncated when has_more is true but next_cursor is empty', async () => {
    const fetchPage = vi.fn().mockResolvedValue(page(['a'], '', true))
    const result = await collectAllEntries(fetchPage)
    expect(fetchPage).toHaveBeenCalledTimes(1)
    expect(result.truncated).toBe(true)
  })

  it('propagates a rejecting fetcher instead of returning a partial list', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page(['a'], 'c1', true))
      .mockRejectedValueOnce(new Error('boom'))
    await expect(collectAllEntries(fetchPage)).rejects.toThrow('boom')
    expect(fetchPage).toHaveBeenCalledTimes(2)
  })
})
