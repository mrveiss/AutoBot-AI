// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** Several resyncs during one read ask for one more read, not one each (#24556). */
import { describe, it, expect, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { coalescedRead } from '../coalescedRead'

describe('coalescedRead', () => {
  it('runs one read at a time and one more for the calls made meanwhile', async () => {
    const finish: Array<() => void> = []
    const read = vi.fn(() => new Promise<void>((resolve) => finish.push(resolve)))
    const reread = coalescedRead(read)

    reread()
    reread()
    reread()
    expect(read).toHaveBeenCalledTimes(1)

    finish[0]()
    await flushPromises()
    expect(read).toHaveBeenCalledTimes(2)

    finish[1]()
    await flushPromises()
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('reads again after a read that failed', async () => {
    const read = vi.fn().mockRejectedValueOnce(new Error('down')).mockResolvedValue(undefined)
    const reread = coalescedRead(read)

    reread()
    await flushPromises()
    reread()
    await flushPromises()

    expect(read).toHaveBeenCalledTimes(2)
  })
})
