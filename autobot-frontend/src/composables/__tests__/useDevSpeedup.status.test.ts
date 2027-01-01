// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** GET /dev-speedup/status in useDevSpeedup (#20973). */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError } from '@autobot/ui'

const call = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))

import { useDevSpeedup } from '@/composables/useDevSpeedup'

const answer = { status: 'operational', capabilities: { npu_acceleration: false }, search_index: { total_files_indexed: 3 } }

describe('useDevSpeedup fetchStatus', () => {
  beforeEach(() => {
    call.mockReset()
  })

  it('requests the status of the given source', async () => {
    call.mockResolvedValue(answer)
    const { fetchStatus, indexStatus, indexStatusError } = useDevSpeedup()

    await fetchStatus('src a')

    expect(call).toHaveBeenCalledWith('get', '/api/dev-speedup/status', { query: { source_id: 'src a' } })
    expect(indexStatus.value).toEqual(answer)
    expect(indexStatusError.value).toBeNull()
  })

  it('shows the server reason of a refused request, not the HTTP error text', async () => {
    call.mockRejectedValue(HttpError.withDetail(404, 'Not Found', 'Source not found'))
    const { fetchStatus, indexStatus, indexStatusError } = useDevSpeedup()

    await fetchStatus('gone')

    expect(indexStatusError.value).toBe('Source not found')
    expect(indexStatus.value).toBeNull()
  })

  it('treats an index read error answered with 200 as a failure', async () => {
    call.mockResolvedValue({ ...answer, search_index: { status: 'error', error: 'Failed to retrieve index status' } })
    const { fetchStatus, indexStatus, indexStatusError } = useDevSpeedup()

    await fetchStatus('src')

    expect(indexStatusError.value).toBe('Failed to retrieve index status')
    expect(indexStatus.value).toBeNull()
  })
})
