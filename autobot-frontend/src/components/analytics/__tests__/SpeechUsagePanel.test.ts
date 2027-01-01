// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** External speech in the cost view: a cost nobody knows is said to be unknown, never $0 (#24516). */

import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const call = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ default: { call: (...args: unknown[]) => call(...args) } }))

import SpeechUsagePanel from '../SpeechUsagePanel.vue'

const row = {
  direction: 'output',
  provider: 'OpenAI-compatible speech server',
  model: 'voice-model',
  unit: 'characters',
  amount: 120,
  amount_unknown_requests: 0,
  requests: 3,
  failed: 1,
  known_cost_usd: 0,
  unknown_cost_requests: 3,
}

async function panel(rows: Array<typeof row>) {
  const sum = (key: 'requests' | 'failed' | 'known_cost_usd' | 'unknown_cost_requests') =>
    rows.reduce((total, item) => total + item[key], 0)
  call.mockResolvedValue({
    rows,
    requests: sum('requests'),
    failed: sum('failed'),
    known_cost_usd: sum('known_cost_usd'),
    unknown_cost_requests: sum('unknown_cost_requests'),
  })
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(SpeechUsagePanel, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('SpeechUsagePanel', () => {
  it('shows an unknown cost as unknown in the row and the total', async () => {
    const wrapper = await panel([row])
    expect(call).toHaveBeenCalledWith('get', '/api/analytics/cost/speech')
    expect(wrapper.find('[data-testid="speech-cost"]').text()).toBe('unknown')
    expect(wrapper.find('[data-testid="speech-total"]').text()).toBe('Speech cost: unknown')
    expect(wrapper.text()).not.toContain('$0')
  })

  it('shows the known cost beside the count it does not cover', async () => {
    const priced = { ...row, model: 'priced', requests: 1, failed: 0, known_cost_usd: 0.5, unknown_cost_requests: 0 }
    const wrapper = await panel([row, priced])
    expect(wrapper.find('[data-testid="speech-total"]').text()).toBe('Speech cost: $0.5000 + 3 unknown')
  })
})
