// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #16326: a total of sessions whose cost is all unknown is not shown as zero.
import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const sessions = vi.hoisted(() => ({ list: [] as { estimated_cost_usd: number | null }[] }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: async () => ({}) }) }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: false }) }))
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: async () => new Response(JSON.stringify(sessions.list)),
}))

import UsageView from '../UsageView.vue'

async function costShown(costs: (number | null)[]): Promise<string> {
  sessions.list = costs.map((cost) => ({
    session_id: String(Math.random()), model: 'm', started_at: '2026-01-01T00:00:00Z', duration_s: 1,
    audio_in_s: 0, audio_out_s: 0, input_tokens: 1, output_tokens: 1, tool_calls: 0,
    estimated_cost_usd: cost, disconnect_reason: 'normal',
  }))
  const wrapper = mount(UsageView, { global: { mocks: { $t: (k: string) => k }, stubs: { Icon: true } } })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text().includes('Realtime'))!.trigger('click')
  await flushPromises()
  return wrapper.findAll('.stat-card')[2].get('.stat-value').text()
}

describe('UsageView realtime cost total', () => {
  it('shows no amount when no cost is known, and the known amount otherwise', async () => {
    expect(await costShown([null, null])).toBe('—')
    expect(await costShown([null, 0.5])).toBe('$0.5000')
    expect(await costShown([0])).toBe('$0.0000')
  })
})
