// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** ConnectorHistoryPanel (#24337): a run's warnings are counted, listed, and told apart from errors by words. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { ref } from 'vue'
import en from '@/i18n/locales/en.json'
import ConnectorHistoryPanel from '../ConnectorHistoryPanel.vue'
import { fetchConnectorHistory } from '@/composables/knowledge/useConnectorJob'
import type { ConnectorHistoryEntry } from '@/types/knowledgeBase'

vi.mock('@/composables/knowledge/useConnectorJob', () => ({
  fetchConnectorHistory: vi.fn(),
  useConnectorJob: () => ({
    jobState: ref(null), isPolling: ref(false), pollFailed: ref(false), start: vi.fn(), stop: vi.fn()
  })
}))

const entry = (over: Partial<ConnectorHistoryEntry>): ConnectorHistoryEntry => ({
  connector_id: 'c1', started_at: '2026-12-30T10:00:00Z', completed_at: null, status: 'success',
  added: 1, updated: 0, deleted: 0, errors: [], duration_seconds: 1, sources_total: 1, sources_done: 1,
  ...over
})

async function panel(entries: ConnectorHistoryEntry[]) {
  vi.mocked(fetchConnectorHistory).mockResolvedValue(entries)
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(ConnectorHistoryPanel, { props: { connectorId: 'c1' }, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

const TOGGLE = '[data-testid="history-details-toggle"]'

describe('ConnectorHistoryPanel warnings', () => {
  beforeEach(() => vi.clearAllMocks())

  it('counts the warnings of a run and opens their list', async () => {
    const wrapper = await panel([entry({ warnings: ['The title is empty', 'A folder was passed over'] })])
    expect(wrapper.find(TOGGLE).text()).toBe('Warnings: 2')
    expect(wrapper.find(TOGGLE).attributes('aria-expanded')).toBe('false')

    await wrapper.find(TOGGLE).trigger('click')

    const list = wrapper.find('[data-testid="history-warnings"]')
    expect(list.find('h4').text()).toBe('Warnings')
    expect(list.findAll('li').map(li => li.text())).toEqual(['The title is empty', 'A folder was passed over'])
    expect(wrapper.find('[data-testid="history-errors"]').exists()).toBe(false)
  })

  it('names errors and warnings apart in words', async () => {
    const wrapper = await panel([entry({ status: 'partial', errors: ['page 2'], warnings: ['empty title'] })])
    await wrapper.find(TOGGLE).trigger('click')

    expect(wrapper.find(TOGGLE).text()).toContain('Errors: 1')
    expect(wrapper.find(TOGGLE).text()).toContain('Warnings: 1')
    expect(wrapper.find('[data-testid="history-errors"] h4').text()).toBe('Errors')
    expect(wrapper.find('[data-testid="history-warnings"] h4').text()).toBe('Warnings')
  })

  it('shows a run with warnings only as a success', async () => {
    const wrapper = await panel([entry({ warnings: ['empty title'] })])

    expect(wrapper.find('.row-main').text()).toContain('success')
    expect(wrapper.find('.row-errors').exists()).toBe(false)
  })

  it('shows an entry stored before warnings existed', async () => {
    const wrapper = await panel([entry({})])

    expect(wrapper.find('.row-main').text()).toContain('success')
    expect(wrapper.find(TOGGLE).exists()).toBe(false)
  })
})
