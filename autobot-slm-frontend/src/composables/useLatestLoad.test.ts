// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, expect, it } from 'vitest'
import { useLatestLoad } from './useLatestLoad'

function deferred() {
  let resolve!: (value: string) => void
  let reject!: (err: Error) => void
  const promise = new Promise<string>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

describe('useLatestLoad (#14778)', () => {
  it('sets the data, then reports a failure, then clears it at the next request', async () => {
    const { load, error, loading } = useLatestLoad()
    const applied: string[] = []
    await load(async () => 'a', (v) => { applied.push(v) }, () => 'failed')
    expect(applied).toEqual(['a'])
    await load(() => Promise.reject(new Error('x')), (v) => { applied.push(v) }, () => 'failed')
    expect(error.value).toBe('failed')
    expect(loading.value).toBe(false)
    await load(async () => 'b', (v) => { applied.push(v) }, () => 'failed')
    expect(error.value).toBeNull()
    expect(applied).toEqual(['a', 'b'])
  })

  it.each(['resolve', 'reject'] as const)('keeps the newest reply when an older request ends with %s', async (end) => {
    const { load, error, loading } = useLatestLoad()
    const older = deferred()
    const newer = deferred()
    const applied: string[] = []
    const first = load(() => older.promise, (v) => { applied.push(v) }, () => 'failed')
    const second = load(() => newer.promise, (v) => { applied.push(v) }, () => 'failed')
    if (end === 'resolve') older.resolve('old')
    else older.reject(new Error('old'))
    await first
    expect(loading.value).toBe(true)
    expect(error.value).toBeNull()
    newer.resolve('new')
    await second
    expect(applied).toEqual(['new'])
    expect(loading.value).toBe(false)
  })

  it('a cancelled request changes nothing when it ends, and leaves no error or loading state', async () => {
    const { load, cancel, error, loading } = useLatestLoad()
    await load(() => Promise.reject(new Error('x')), () => {}, () => 'failed')
    cancel()
    expect(error.value).toBeNull()
    const pending = deferred()
    const applied: string[] = []
    const request = load(() => pending.promise, (v) => { applied.push(v) }, () => 'failed')
    cancel()
    expect(loading.value).toBe(false)
    pending.resolve('late')
    await request
    expect(applied).toEqual([])
  })
})
