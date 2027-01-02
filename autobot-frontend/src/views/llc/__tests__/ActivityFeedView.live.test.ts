// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// ActivityFeedView.vue live updates (#11371): rows published on company:{id} are prepended without a
// poll, applied filters and duplicates are respected, a resync reads the rows again, and polling runs
// only while the socket is down.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { ref, type Ref } from 'vue'
import en from '@/i18n/locales/en.json'

type Listener = (event: { event_type: string; payload: Record<string, unknown> }) => void
interface Live {
  isConnected: Ref<boolean> | null
  listeners: Map<string, Listener>
  resyncs: Map<string, () => void>
}
const live = vi.hoisted((): Live => ({ isConnected: null, listeners: new Map(), resyncs: new Map() }))
const llcGet = vi.hoisted(() => vi.fn())
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: llcGet }) }))
vi.mock('@/composables/useEventBus', () => ({
  useEventBus: () => ({
    isConnected: live.isConnected,
    subscribe: (channel: string, callback: Listener, onResync: () => void) => {
      live.listeners.set(channel, callback)
      live.resyncs.set(channel, onResync)
    },
  }),
}))
import ActivityFeedView from '../ActivityFeedView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', missingWarn: false, messages: { en } })
const row = (id: string, action: string) => ({
  id,
  company_id: 'c1',
  actor_type: 'system',
  actor_agent_id: null,
  actor_user_id: null,
  entity_type: 'work_item',
  entity_id: `entity-${id}`,
  action,
  occurred_at: '2027-01-01T10:00:00+00:00',
})
const publish = (payload: Record<string, unknown>) =>
  live.listeners.get('company:c1')?.({ event_type: 'llc:activity_created', payload })

async function mountView() {
  const w = mount(ActivityFeedView, { props: { companyId: 'c1' }, global: { plugins: [i18n] } })
  await flushPromises()
  return w
}
const actions = (w: Awaited<ReturnType<typeof mountView>>) => w.findAll('.event-action').map((e) => e.text())

describe('ActivityFeedView live updates', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    live.isConnected = ref(true)
    live.listeners.clear()
    live.resyncs.clear()
    llcGet.mockImplementation(() =>
      Promise.resolve({ items: [row('1', 'first')], total: 1, page: 1, page_size: 50, has_next: false }),
    )
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('prepends a published row once, without another request', async () => {
    const w = await mountView()
    publish(row('2', 'second'))
    publish(row('2', 'second'))
    await flushPromises()
    expect(actions(w)).toEqual(['second', 'first'])
    expect(llcGet).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('leaves out a published row the applied filter excludes', async () => {
    const w = await mountView()
    await w.find('.feed-filters select').setValue('agent')
    await flushPromises()
    publish(row('2', 'second'))
    await flushPromises()
    expect(actions(w)).toEqual(['first'])
    w.unmount()
  })

  it('reads the rows again on a resync, once more when it comes during a read (#24556)', async () => {
    const w = await mountView()
    live.resyncs.get('company:c1')?.()
    live.resyncs.get('company:c1')?.()
    await flushPromises()
    expect(llcGet).toHaveBeenCalledTimes(3)
    w.unmount()
  })

  it('polls only while the live connection is down, and refetches on reconnect', async () => {
    const w = await mountView()
    await vi.advanceTimersByTimeAsync(15000)
    expect(llcGet).toHaveBeenCalledTimes(1)
    live.isConnected!.value = false
    await vi.advanceTimersByTimeAsync(15000)
    expect(llcGet).toHaveBeenCalledTimes(2)
    live.isConnected!.value = true
    await flushPromises()
    expect(llcGet).toHaveBeenCalledTimes(3)
    w.unmount()
  })
})
