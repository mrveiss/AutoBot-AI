// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #16825, moved with the pricing screen (#17815): the routes and shapes of api/admin_pricing.py.

import { describe, it, expect, vi } from 'vitest'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import { useAdminPricingApi } from './useAdminPricingApi'

describe('useAdminPricingApi', () => {
  it('returns the providers map of /admin/pricing/status, empty when the field is missing', async () => {
    const providers = { openai: { last_attempt_at: null, last_refresh_at: null, success: true, model_count: 12 } }
    backendClient.get.mockResolvedValueOnce({ providers }).mockResolvedValueOnce({})
    expect(await useAdminPricingApi().fetchStatus()).toEqual(providers)
    expect(await useAdminPricingApi().fetchStatus()).toEqual({})
    expect(backendClient.get).toHaveBeenCalledWith('/admin/pricing/status')
  })

  it('refreshes with a POST', async () => {
    backendClient.post.mockResolvedValue({ sources: {}, written: 5 })
    expect((await useAdminPricingApi().refreshNow()).written).toBe(5)
    expect(backendClient.post).toHaveBeenCalledWith('/admin/pricing/refresh')
  })

  it('addresses one model by its encoded provider and name', async () => {
    backendClient.put.mockResolvedValue({ stored: true })
    backendClient.delete.mockResolvedValue({ deleted: true })
    const api = useAdminPricingApi()
    expect(await api.setOverride('open ai', 'gpt-4o', { input_per_1m: 1, output_per_1m: 2 })).toBe(true)
    expect(await api.deleteOverride('anthropic', 'a/b')).toBe(true)
    expect(backendClient.put).toHaveBeenCalledWith('/admin/pricing/open%20ai/gpt-4o', { input_per_1m: 1, output_per_1m: 2 })
    expect(backendClient.delete).toHaveBeenCalledWith('/admin/pricing/anthropic/a%2Fb')
  })
})
