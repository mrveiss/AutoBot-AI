// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** A resync listener given to `useEventBus().subscribe` is registered, and removed with it (#24508). */
import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { defineComponent, h } from 'vue'

const service = vi.hoisted(() => {
  const stopEvents = vi.fn()
  const stopResync = vi.fn()
  return {
    stopEvents,
    stopResync,
    subscribe: vi.fn(() => stopEvents),
    onResync: vi.fn(() => stopResync),
  }
})

vi.mock('@/services/LiveEventService', () => ({ default: service }))

import { useEventBus } from '../useEventBus'
import { coalescedRead } from '@/utils/coalescedRead'

describe('useEventBus resync', () => {
  it('registers the listener and removes it on unsubscribe', () => {
    const onEvent = vi.fn()
    const onResync = vi.fn()

    const unsubscribe = useEventBus().subscribe('global', onEvent, onResync)

    expect(service.onResync).toHaveBeenCalledWith('global', onResync)
    unsubscribe()
    expect(service.stopEvents).toHaveBeenCalledTimes(1)
    expect(service.stopResync).toHaveBeenCalledTimes(1)
  })

  it('removes the events and the resync listener when the component goes', () => {
    service.stopEvents.mockClear()
    service.stopResync.mockClear()
    const wrapper = mount(
      defineComponent({
        setup() {
          useEventBus().subscribe('global', vi.fn(), vi.fn())
          return () => h('div')
        },
      }),
    )

    wrapper.unmount()

    expect(service.stopEvents).toHaveBeenCalledTimes(1)
    expect(service.stopResync).toHaveBeenCalledTimes(1)
  })
})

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
