// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24526: the sandbox delete takes the same two flags as the file manager.
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => api }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))
vi.mock('@/i18n', () => ({ default: { global: { t: (key: string) => key } } }))

import { useFileSandbox } from '../useFileSandbox'

describe('useFileSandbox delete flags (#24526)', () => {
  beforeEach(() => {
    api.get.mockReset()
    api.delete.mockReset()
  })

  it.each([
    [undefined, ''],
    [{ recursive: true }, '&recursive=true'],
    [{ recursive: true, force: true }, '&recursive=true&force=true'],
  ])('with %o the URL carries exactly those flags', async (flags, query) => {
    api.get.mockResolvedValue({ tree: [] })
    api.delete.mockResolvedValue(undefined)
    await useFileSandbox().deleteItem('a', flags)
    expect(api.delete).toHaveBeenCalledWith(`/api/sandbox/files/delete?path=a${query}`)
  })
})
