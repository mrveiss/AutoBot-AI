// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * A cached result older than the source's last sync is shown with a notice saying so (#17982):
 * the real fetchers load the cached routes, the real notice reads what they flagged.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { computed, defineComponent, h, nextTick, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const fetchWithAuth = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: (...a: unknown[]) => fetchWithAuth(...a) }))
vi.mock('@/config/AppConfig.js', () => ({
  default: { getServiceUrl: vi.fn(async () => 'http://backend'), getApiUrl: vi.fn(async () => 'http://backend/api') },
}))

import { useAnalyticsDataFetchers } from '@/composables/analytics/useAnalyticsDataFetchers'
import StaleResultNotice from '../StaleResultNotice.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const respond = (body: unknown) => ({ ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) })
const ROW = { file1: 'a', file2: 'b', similarity: 90, lines: 4 }
const NOTICE = '[data-testid="stale-result-notice"]'

type Fetchers = ReturnType<typeof useAnalyticsDataFetchers>

function host(source = ref('s1')) {
  const captured: { fetchers?: Fetchers } = {}
  const Host = defineComponent({
    setup() {
      captured.fetchers = useAnalyticsDataFetchers({
        rootPath: ref('/repo'),
        sourceIdParam: computed(() => `source_id=${source.value}`),
        sourceIdQuery: computed(() => ({ source_id: source.value })),
        withSourceId: (url: string) => `${url}${url.includes('?') ? '&' : '?'}source_id=${source.value}`,
        t: (key: string) => key,
        showToast: vi.fn(),
        notify: vi.fn(),
      } as unknown as Parameters<typeof useAnalyticsDataFetchers>[0])
      return () => [
        h(StaleResultNotice, { kind: 'duplicates' }),
        h(StaleResultNotice, { kind: 'dependencies' }),
        h(StaleResultNotice, { kind: 'importTree' }),
      ]
    },
  })
  const wrapper = mount(Host, { global: { plugins: [i18n] } })
  return { wrapper, fetchers: captured.fetchers as Fetchers }
}

describe('stale cached results (#17982)', () => {
  beforeEach(() => {
    fetchWithAuth.mockReset()
  })

  it('cached duplicates flagged stale show the notice; a full scan clears it', async () => {
    fetchWithAuth.mockResolvedValue(respond({ status: 'success', from_cache: true, stale: true, duplicates: [ROW] }))
    const { wrapper, fetchers } = host()
    await fetchers.loadCachedDuplicates()
    await flushPromises()
    expect(wrapper.findAll(NOTICE)).toHaveLength(1)
    expect(wrapper.text()).toContain(en.analytics.codebase.staleResult.message)
    expect(fetchers.duplicateAnalysis.value).toHaveLength(1) // served, not hidden

    fetchWithAuth.mockResolvedValue(respond({ status: 'success', duplicates: [ROW] }))
    await fetchers.getDuplicatesData()
    await flushPromises()
    expect(wrapper.find(NOTICE).exists()).toBe(false)
  })

  it('a failed duplicates scan clears the rows and the notice with them', async () => {
    fetchWithAuth.mockResolvedValue(respond({ status: 'success', from_cache: true, stale: true, duplicates: [ROW] }))
    const { wrapper, fetchers } = host()
    await fetchers.loadCachedDuplicates()
    await flushPromises()
    expect(wrapper.findAll(NOTICE)).toHaveLength(1)

    fetchWithAuth.mockResolvedValue({ ok: false, status: 404, json: async () => ({}), text: async () => '{}' })
    await fetchers.getDuplicatesData()
    await flushPromises()
    expect(fetchers.duplicateAnalysis.value).toEqual([])
    expect(wrapper.find(NOTICE).exists()).toBe(false)
  })

  it('cached duplicates that are current show no notice', async () => {
    fetchWithAuth.mockResolvedValue(respond({ status: 'success', from_cache: true, stale: false, duplicates: [ROW] }))
    const { wrapper, fetchers } = host()
    await fetchers.loadCachedDuplicates()
    await flushPromises()
    expect(wrapper.find(NOTICE).exists()).toBe(false)
  })

  it('a stale cached answer for the previous source that arrives after a switch does not flag the new source', async () => {
    const source = ref('s1')
    let release: (response: unknown) => void = () => {}
    fetchWithAuth.mockImplementation((url: string) =>
      url.includes('/duplicates/cached')
        ? new Promise((resolve) => { release = resolve }) // s1's answer is held until after the switch
        : Promise.resolve(respond({ status: 'success', partial: false, run: null })),
    )
    const { wrapper, fetchers } = host(source)
    const late = fetchers.loadCachedDuplicates()
    await flushPromises()
    source.value = 's2'
    await nextTick()
    await flushPromises()
    release(respond({ status: 'success', from_cache: true, stale: true, duplicates: [ROW] }))
    await late // resolves once the held answer has been handled
    await flushPromises()
    expect(wrapper.find(NOTICE).exists()).toBe(false)
  })

  it('stale cached dependencies and import tree are each flagged', async () => {
    fetchWithAuth.mockImplementation(async (url: string) =>
      respond(
        url.includes('/dependencies/cached')
          ? { status: 'success', stale: true, dependency_data: { nodes: [], edges: [] } }
          : { status: 'success', stale: true, import_tree: [{ name: 'm', path: 'm.py' }] },
      ),
    )
    const { wrapper, fetchers } = host()
    await fetchers.loadCachedDependencies()
    await fetchers.loadCachedImportTree()
    await flushPromises()
    expect(wrapper.findAll(NOTICE)).toHaveLength(2)
    expect(fetchers.dependencyData.value).not.toBeNull()
    // #24509: the export names the source by its id, not by the `source_id=` query text
    expect((fetchers.dependencyData.value as { run?: { source_id?: string } }).run?.source_id).toBe('s1')
    expect(fetchers.importTreeData.value).toHaveLength(1)
  })
})
