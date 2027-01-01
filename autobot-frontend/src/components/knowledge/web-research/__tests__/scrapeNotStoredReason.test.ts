// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #23753: a page that was not stored says why, in the server's own sentence. */

import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const { rawRequest } = vi.hoisted(() => ({ rawRequest: vi.fn() }))

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/utils/ApiClient', () => ({ default: { rawRequest } }))
vi.mock('@/composables/usePermissions', () => ({
  usePermissions: () => ({ holdsPermission: () => true }),
}))

import ScrapeTab from '../ScrapeTab.vue'

const REASON = 'Content from a web page was held back.'

async function statusAfter(indexed: boolean, headers: Record<string, string>) {
  const answer = { url: 'https://example.com', metadata: { title: 'Page', fetched_at: 'now' }, indexed }
  rawRequest.mockResolvedValue(new Response(JSON.stringify(answer), { headers }))
  const wrapper = mount(ScrapeTab)
  await wrapper.find('input[type="url"]').setValue('https://example.com')
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(wrapper.find('.wr-result__title').text()).toBe('Page')
  return wrapper.find('[role="status"]').text()
}

describe('ScrapeTab says why a page was not stored (#23753)', () => {
  it('shows the reason of a refused page', async () => {
    expect(await statusAfter(false, { 'X-Not-Indexed-Reason': REASON })).toBe(REASON)
  })

  it('shows none for a stored page', async () => {
    expect(await statusAfter(true, {})).toBe('')
  })

  it('shows none for an answer without the header', async () => {
    expect(await statusAfter(false, {})).toBe('')
  })
})
