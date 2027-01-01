// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #24503: a board event places a card and reads that one card again.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { defineComponent, h, ref } from 'vue'
import type { BoardCard } from '@/views/llc/workItemTypes'
import { CARD_REREAD_DELAY_MS, useBoardLiveCards } from '../useBoardLiveCards'

const get = vi.fn()
const handlers: Array<(ev: { payload: Record<string, unknown> }) => void> = []

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/composables/useLiveEvents', () => ({
  useLiveEvents: () => ({
    subscribe: vi.fn((_channel: string, handler: (typeof handlers)[number]) => handlers.push(handler)),
  }),
}))

const card = (over: Partial<BoardCard> = {}) =>
  ({ id: 'wi-1', column_id: 'col-a', assignee_name: 'Old', linked_pr_urls: [], ...over }) as BoardCard
const answer = (name: string) => ({ id: 'wi-1', assignee_name: name, linked_pr_urls: [] })
const event = (col: string | null = 'col-b', wid = 'wi-1') =>
  handlers.at(-1)!({ payload: { work_item_id: wid, column_id: col } })

function host() {
  const items = ref<BoardCard[]>([card()])
  const moving = new Set<string>()
  let cards!: ReturnType<typeof useBoardLiveCards>
  const wrapper = mount(
    defineComponent({
      setup() {
        cards = useBoardLiveCards({ boardId: ref('b1'), items, isMoving: id => moving.has(id) })
        cards.subscribeBoard()
        return () => h('div')
      },
    }),
  )
  return { items, moving, wrapper, cards }
}

async function wait() {
  await vi.advanceTimersByTimeAsync(CARD_REREAD_DELAY_MS)
  await flushPromises()
}

/** Each call of `get` waits until the test answers it. */
function heldReads() {
  const resolvers: Array<(value: unknown) => void> = []
  get.mockImplementation(() => new Promise(resolve => resolvers.push(resolve)))
  return resolvers
}

describe('useBoardLiveCards (#24503)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    get.mockReset()
    get.mockResolvedValue(answer('New'))
    handlers.length = 0
  })
  afterEach(() => vi.useRealTimers())

  it('places the card at once, then reads it once for a burst of events', async () => {
    const { items } = host()
    event()
    event()
    expect(items.value[0].column_id).toBe('col-b')
    await wait()

    expect(get).toHaveBeenCalledTimes(1)
    expect(get).toHaveBeenCalledWith('/api/llc/work-items/wi-1')
    expect(items.value[0]).toMatchObject({ assignee_name: 'New', column_id: 'col-b' })
  })

  it('brings a card the board does not hold, into the column the event names', async () => {
    const { items } = host()
    get.mockResolvedValue({ ...answer('Back'), id: 'wi-9', identifier: 'WI-9' })
    event('col-b', 'wi-9')
    await wait()

    const brought = { id: 'wi-9', identifier: 'WI-9', column_id: 'col-b', assignee_name: 'Back' }
    expect(items.value.at(-1)).toMatchObject(brought)
  })

  it('takes the card off for a null column, and back on when it returns', async () => {
    const { items } = host()
    event(null)
    expect(items.value).toEqual([])
    await wait()
    expect(get).not.toHaveBeenCalled()

    get.mockResolvedValue({ ...answer('New'), identifier: 'WI-1' })
    event('col-a')
    await wait()
    expect(items.value.map(i => [i.id, i.column_id])).toEqual([['wi-1', 'col-a']])
  })

  it('brings the card although the first read of it failed while another event was waiting', async () => {
    const { items } = host()
    const failures: Array<(reason: Error) => void> = []
    get.mockImplementationOnce(() => new Promise((_resolve, reject) => failures.push(reject)))
    get.mockResolvedValue({ ...answer('Back'), id: 'wi-9', identifier: 'WI-9' })
    event('col-b', 'wi-9')
    await wait()
    event('col-c', 'wi-9')
    failures[0](new Error('gone'))
    await flushPromises()
    await wait()

    expect(items.value.at(-1)).toMatchObject({ id: 'wi-9', column_id: 'col-c' })
  })

  it('does not bring a card back from a read that a null column overtook', async () => {
    const { items, moving } = host()
    const reads = heldReads()
    moving.add('wi-1')
    event(null)
    moving.delete('wi-1')
    event('col-a')
    await wait()
    event(null)
    reads[0](answer('Late'))
    await flushPromises()

    expect(items.value).toEqual([])
  })

  it('drops an older answer that arrives after a newer one', async () => {
    const { items } = host()
    const reads = heldReads()
    event()
    await wait()
    event()
    await wait()
    reads[1](answer('Newer'))
    await flushPromises()
    reads[0](answer('Older'))
    await flushPromises()

    expect(items.value[0].assignee_name).toBe('Newer')
  })

  it('waits for a move in flight, and keeps the card object it holds', async () => {
    const { items, moving } = host()
    const dragged = items.value[0]
    moving.add('wi-1')
    event()
    await wait()
    expect(get).not.toHaveBeenCalled()

    moving.delete('wi-1')
    await wait()
    expect(get).toHaveBeenCalledTimes(1)
    expect(items.value[0]).toBe(dragged)
    expect(dragged.assignee_name).toBe('New')
  })

  it('reads again when the viewer saved the card while a read was under way', async () => {
    const { items, cards } = host()
    const reads = heldReads()
    event()
    await wait()
    cards.noteSaved('wi-1')
    reads[0](answer('Before the save'))
    await flushPromises()
    expect(items.value[0].assignee_name).toBe('Old')

    await wait()
    reads[1](answer('Saved'))
    await flushPromises()
    expect(items.value[0].assignee_name).toBe('Saved')
  })

  it('leaves the card as it was when the item cannot be read', async () => {
    const { items } = host()
    get.mockRejectedValue(new Error('404'))
    event()
    await wait()

    expect(items.value[0]).toMatchObject({ assignee_name: 'Old', column_id: 'col-b' })
  })

  it('reads nothing after unmount', async () => {
    const { wrapper } = host()
    event()
    wrapper.unmount()
    await wait()

    expect(get).not.toHaveBeenCalled()
  })
})
