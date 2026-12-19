// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach } from 'vitest'

const get = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ default: { get: (...a: unknown[]) => get(...a) } }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))

import { useAvailableModels } from '../useAvailableModels'

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const payload = { models: [{ name: 'm1' }], providers_queried: ['ollama'], providers_errored: [] }

describe('useAvailableModels retry (#23175)', () => {
  beforeEach(() => get.mockReset())

  it('joins a fetch already in flight instead of issuing a second request', async () => {
    const d = deferred<typeof payload>()
    get.mockReturnValueOnce(d.promise)
    const m = useAvailableModels()
    const first = m.fetchModels()
    const second = m.fetchModels()
    expect(get).toHaveBeenCalledTimes(1)
    d.resolve(payload)
    await Promise.all([first, second])
    expect(m.modelNames.value).toEqual(['m1'])
  })

  it('keeps the error while a retry is in flight and clears it on success', async () => {
    get.mockRejectedValueOnce(new Error('Network Error'))
    const m = useAvailableModels()
    await m.fetchModels()
    expect(m.error.value).toBe('Network Error')
    const d = deferred<typeof payload>()
    get.mockReturnValueOnce(d.promise)
    const retry = m.fetchModels()
    expect(m.error.value).toBe('Network Error')
    d.resolve(payload)
    await retry
    expect(m.error.value).toBeNull()
  })

  it('issues a fresh request once the previous one has settled', async () => {
    get.mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce(payload)
    const m = useAvailableModels()
    await m.fetchModels()
    await m.fetchModels()
    expect(get).toHaveBeenCalledTimes(2)
  })
  it('a joined fetch that fails settles both callers and keeps the error set', async () => {
    get.mockRejectedValueOnce(new Error('first'))
    const m = useAvailableModels()
    await m.fetchModels()
    const d = deferred<typeof payload>()
    get.mockReturnValueOnce(d.promise)
    const a = m.fetchModels()
    const b = m.fetchModels()
    expect(get).toHaveBeenCalledTimes(2)
    d.reject(new Error('second'))
    await Promise.all([a, b])
    expect(m.error.value).toBe('second')
  })
})
