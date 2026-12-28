// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** Overlapping lookups: the newest answer stays, whatever order they arrive in (#23708). */
import { describe, it, expect, vi } from 'vitest'

const call = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))

import { refreshRealtimeProvider, shownRealtimeProvider } from '../useRealtimeProvider'

const chosen = (id: string) => ({ selected: id, providers: [{ id, name: id, configured: true, transport: 'webrtc' }] })

describe('refreshRealtimeProvider', () => {
  it('drops an older answer that arrives last', async () => {
    let answerOlder: (value: unknown) => void = () => undefined
    call.mockReturnValueOnce(new Promise((resolve) => (answerOlder = resolve))).mockResolvedValueOnce(chosen('new'))
    const older = refreshRealtimeProvider()
    await refreshRealtimeProvider()
    answerOlder(chosen('old'))
    await older

    expect(shownRealtimeProvider()).toBe('new')
  })
})
