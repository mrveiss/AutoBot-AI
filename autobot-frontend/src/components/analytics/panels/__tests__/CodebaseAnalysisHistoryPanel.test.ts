// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The analysis history panel lists stored analyses, shows its empty state, deletes after confirmation
 * and compares two files through the useCodeIntelligence client (#18748).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const client = vi.hoisted(() => ({
  analysisHistory: null as unknown,
  trends: null as unknown,
  getAnalysisHistory: vi.fn(),
  deleteAnalysis: vi.fn(),
  getTrends: vi.fn(),
  compareCode: vi.fn(),
  confirm: vi.fn(),
}))

vi.mock('@/composables/useCodeIntelligence', () => ({
  useCodeIntelligence: () => ({
    analysisHistory: client.analysisHistory,
    trends: client.trends,
    error: { value: null },
    getAnalysisHistory: client.getAnalysisHistory,
    deleteAnalysis: client.deleteAnalysis,
    getTrends: client.getTrends,
    compareCode: client.compareCode,
  }),
}))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: client.confirm }) }))

import CodebaseAnalysisHistoryPanel from '../CodebaseAnalysisHistoryPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const intel = en.analytics.codebase.intelligence

function entry(id: string, filename: string, score: number) {
  return { id, filename, language: 'python', quality_score: score, timestamp: '2026-12-01T10:00:00Z' }
}

function mountPanel(entries: unknown[]) {
  client.analysisHistory = ref(entries)
  client.trends = ref([])
  return mount(CodebaseAnalysisHistoryPanel, {
    global: { plugins: [i18n], stubs: { Icon: true } },
  })
}

describe('CodebaseAnalysisHistoryPanel (#18748)', () => {
  beforeEach(() => {
    Object.values(client).forEach(v => typeof v === 'function' && 'mockReset' in v && v.mockReset())
    client.deleteAnalysis.mockResolvedValue(true)
  })

  it('loads history and trends on mount and lists each stored analysis', async () => {
    const wrapper = mountPanel([entry('a1', 'a.py', 90), entry('a2', 'b.py', 55)])
    await flushPromises()
    expect(client.getAnalysisHistory).toHaveBeenCalledTimes(1)
    expect(client.getTrends).toHaveBeenCalledTimes(1)
    expect(wrapper.findAll('.history-item')).toHaveLength(2)
    expect(wrapper.find('.history-score').classes()).toContain('score-high')
  })

  it('shows the empty state when nothing is stored', () => {
    const wrapper = mountPanel([])
    expect(wrapper.findAll('.history-item')).toHaveLength(0)
    expect(wrapper.html()).toContain(intel.analysisHistoryEmpty)
  })

  it('deletes only after the user confirms', async () => {
    const wrapper = mountPanel([entry('a1', 'a.py', 90)])
    client.confirm.mockResolvedValueOnce(false)
    await wrapper.find(`button[aria-label="${intel.analysisHistoryDelete}"]`).trigger('click')
    await flushPromises()
    expect(client.deleteAnalysis).not.toHaveBeenCalled()

    client.confirm.mockResolvedValueOnce(true)
    await wrapper.find(`button[aria-label="${intel.analysisHistoryDelete}"]`).trigger('click')
    await flushPromises()
    expect(client.deleteAnalysis).toHaveBeenCalledWith('a1')
  })

  it('compares the two chosen files', async () => {
    client.compareCode.mockResolvedValue({ similarity_percent: 80, quality_change: -5 })
    const wrapper = mountPanel([entry('a1', 'a.py', 90), entry('a2', 'b.py', 55)])
    const [first, second] = wrapper.findAll('select')
    await first.setValue('a.py')
    await second.setValue('b.py')
    const compare = wrapper.findAll('button').find(b => b.text().includes(intel.analysisCompareAction))
    await compare!.trigger('click')
    await flushPromises()
    expect(client.compareCode).toHaveBeenCalledWith('a.py', 'b.py')
    expect(wrapper.text()).toContain('Similarity 80%')
  })
})
