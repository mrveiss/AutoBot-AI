// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #22311: the panel reports a moved desktop for the node on screen, and reads nothing until the reconnect. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { HttpError } from '@autobot/ui'

const call = vi.fn()
let poll: () => Promise<unknown>
vi.mock('@/utils/ApiClient', () => ({ default: { call: (...a: unknown[]) => call(...a) } }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }))
vi.mock('@/composables/usePollingJob', () => ({
  usePollingJob: (fn: () => Promise<unknown>) => {
    poll = fn
    return { start: vi.fn() }
  }
}))

import DesktopContextPanel from '../DesktopContextPanel.vue'

const moved = () => new HttpError(409, 'refused', { detail: { code: 'desktop_moved' } })
const mountPanel = (scope: () => Record<string, string>) =>
  mount(DesktopContextPanel, { props: { hostId: 'h', scope }, global: { mocks: { $t: (k: string) => k } } })

describe('DesktopContextPanel desktop moved', () => {
  beforeEach(() => call.mockReset())

  it('reports a refusal for the node on screen', async () => {
    call.mockRejectedValue(moved())
    const wrapper = mountPanel(() => ({ node_id: 'node-a' }))
    await poll()
    expect(wrapper.emitted('desktop-moved')).toHaveLength(1)
  })

  it('ignores a refusal for a node since left', async () => {
    let node = 'node-a'
    call.mockImplementation(async () => {
      node = 'node-b'
      throw moved()
    })
    const wrapper = mountPanel(() => ({ node_id: node }))
    await poll()
    expect(wrapper.emitted('desktop-moved')).toBeUndefined()
  })

  it('reads nothing while the desktop has moved, and reads again after', async () => {
    call.mockResolvedValue({ system: {}, desktop: {}, processes: [], timestamp: '' })
    const wrapper = mountPanel(() => ({}))
    await wrapper.setProps({ moved: true })
    await poll()
    expect(call).not.toHaveBeenCalled()
    await wrapper.setProps({ moved: false })
    await poll()
    await flushPromises()
    expect(call).toHaveBeenCalledTimes(1)
  })
})
