// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// The chat's file limit comes from /frontend-config (#22202); without an answer it stays unknown, there is no second default.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const get = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ default: { get: (...args: unknown[]) => get(...args) } }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { useRuntimeFeaturesStore } from '../useRuntimeFeaturesStore'

describe('the chat file limit', () => {
  beforeEach(() => {
    get.mockReset()
    setActivePinia(createPinia())
  })

  it('is what the server answered', async () => {
    get.mockResolvedValue({ features: {}, limits: { chat_attachment_max_bytes: 123 } })
    const store = useRuntimeFeaturesStore()
    expect(store.chatAttachmentMaxBytes).toBeNull()
    await store.load()
    expect(store.chatAttachmentMaxBytes).toBe(123)
  })

  it.each([
    ['an answer without it', () => Promise.resolve({ features: {} })],
    ['a failed load', () => Promise.reject(new Error('down'))],
  ])('stays unknown after %s', async (_name, answer) => {
    get.mockImplementation(answer)
    const store = useRuntimeFeaturesStore()
    await store.load()
    expect(store.chatAttachmentMaxBytes).toBeNull()
  })
})
