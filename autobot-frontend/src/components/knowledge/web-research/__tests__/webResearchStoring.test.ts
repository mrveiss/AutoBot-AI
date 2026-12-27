// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #18122: reading a page is open to anyone signed in, storing it needs
 * `knowledge.write`. A tab must not ask the route to store for a user it will refuse.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Component } from 'vue'

const { request, held } = vi.hoisted(() => ({ request: vi.fn(), held: { write: false } }))

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/composables/knowledge/useWebResearch', () => ({
  useWebResearch: () => ({ crawlSite: request, scrapePage: request, extractData: request }),
}))
vi.mock('@/composables/usePermissions', () => ({
  usePermissions: () => ({
    holdsPermission: (permission: string) => permission === 'knowledge.write' && held.write,
  }),
}))

import CrawlTab from '../CrawlTab.vue'
import ExtractTab from '../ExtractTab.vue'
import ScrapeTab from '../ScrapeTab.vue'

const STORE_LABEL = 'knowledge.webResearch.ingestLabel'

async function submitted(tab: Component, tickStore = false) {
  const wrapper = mount(tab)
  await wrapper.find('input[type="url"]').setValue('https://example.com')
  const label = wrapper.findAll('label').find((l) => l.text().includes(STORE_LABEL))
  if (tickStore) await label!.find('input').setValue(true)
  await wrapper.find('form').trigger('submit')
  return { offered: label !== undefined, sent: request.mock.calls[0][0] }
}

describe.each<[string, Component]>([
  ['CrawlTab', CrawlTab],
  ['ScrapeTab', ScrapeTab],
  ['ExtractTab', ExtractTab],
])('%s asks to store only for a user who may (#18122)', (_name, tab) => {
  beforeEach(() => {
    request.mockReset()
    // The answer never comes: these tests are about what is asked, not about the result view.
    request.mockReturnValue(new Promise(() => {}))
  })

  it('offers no choice and sends ingest: false without the permission', async () => {
    held.write = false
    const { offered, sent } = await submitted(tab)
    expect(offered).toBe(false)
    expect(sent.ingest).toBe(false)
  })

  it('offers the choice and sends it with the permission', async () => {
    held.write = true
    const { offered, sent } = await submitted(tab, true)
    expect(offered).toBe(true)
    expect(sent.ingest).toBe(true)
  })
})
