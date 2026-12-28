// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #12485: enrolling passes the password on, and only a failed run is a failure. */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({ enrollNode: vi.fn(), getNode: vi.fn() }))

vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => api }))

import { useFleetStore } from './fleet'

describe('fleet store enrollNode (#12485)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    api.enrollNode.mockResolvedValue({})
  })

  it('passes the password on', async () => {
    api.getNode.mockResolvedValue({ node_id: 'node-1' })
    await useFleetStore().enrollNode('node-1', 'fresh password')
    expect(api.enrollNode).toHaveBeenCalledWith('node-1', 'fresh password')
  })

  it('does not fail when only the status cannot be read afterwards', async () => {
    api.getNode.mockRejectedValue(new Error('gone'))
    await expect(useFleetStore().enrollNode('node-1')).resolves.toBeUndefined()
  })

  it('fails when the run failed, whatever the read afterwards says', async () => {
    api.enrollNode.mockRejectedValue(new Error('refused'))
    api.getNode.mockResolvedValue({ node_id: 'node-1' })
    await expect(useFleetStore().enrollNode('node-1')).rejects.toThrow('refused')
  })
})
