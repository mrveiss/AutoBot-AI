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
  clearErrors: vi.fn(),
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
    clearErrors: client.clearErrors,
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
    expect(wrapper.findAll('[data-testid="analysis-history-row"]')).toHaveLength(2)
    expect(wrapper.find('.history-score').classes()).toContain('score-high')
  })

  it('shows the empty state when nothing is stored', () => {
    const wrapper = mountPanel([])
    expect(wrapper.findAll('[data-testid="analysis-history-row"]')).toHaveLength(0)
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

  it('reloads the history and the trends after a delete succeeds', async () => {
    const wrapper = mountPanel([entry('a1', 'a.py', 90)])
    await flushPromises()
    client.getAnalysisHistory.mockClear()
    client.getTrends.mockClear()
    client.confirm.mockResolvedValueOnce(true)
    await wrapper.find(`button[aria-label="${intel.analysisHistoryDelete}"]`).trigger('click')
    await flushPromises()
    expect(client.getAnalysisHistory).toHaveBeenCalledTimes(1)
    expect(client.getTrends).toHaveBeenCalledTimes(1)
  })

  it('disables the delete button while a delete is in flight and sends only one DELETE', async () => {
    let finish: (ok: boolean) => void = () => {}
    client.deleteAnalysis.mockReturnValue(new Promise<boolean>(resolve => { finish = resolve }))
    const wrapper = mountPanel([entry('a1', 'a.py', 90)])
    const selector = `button[aria-label="${intel.analysisHistoryDelete}"]`
    client.confirm.mockResolvedValue(true)
    await wrapper.find(selector).trigger('click')
    await flushPromises()
    expect(wrapper.find(selector).attributes('disabled')).toBeDefined()
    await wrapper.find(selector).trigger('click')
    await flushPromises()
    expect(client.deleteAnalysis).toHaveBeenCalledTimes(1)
    finish(true)
    await flushPromises()
    expect(wrapper.find(selector).attributes('disabled')).toBeUndefined()
  })

  it('clears stale errors when it refreshes and resets the comparison when the files change', async () => {
    client.compareCode.mockResolvedValue({ similarity_percent: 80, quality_change: -5 })
    const wrapper = mountPanel([entry('a1', 'a.py', 90), entry('a2', 'b.py', 55)])
    await flushPromises()
    expect(client.clearErrors).toHaveBeenCalledTimes(1)
    const [first, second] = wrapper.findAll('select')
    await first.setValue('a.py')
    await second.setValue('b.py')
    await wrapper.findAll('button').find(b => b.text().includes(intel.analysisCompareAction))!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Similarity 80%')
    const history = client.analysisHistory as { value: unknown[] }
    history.value = [entry('a1', 'a.py', 90), entry('a3', 'c.py', 70)]
    await flushPromises()
    expect(wrapper.text()).not.toContain('Similarity 80%')
    expect((wrapper.findAll('select')[0].element as HTMLSelectElement).value).toBe('')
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

  it('disables the refresh button while a delete is in flight', async () => {
    const wrapper = mountPanel([entry('a1', 'a.py', 90)])
    await flushPromises()
    const refresh = wrapper.find('button.section-refresh-btn')
    let finish: (ok: boolean) => void = () => {}
    client.deleteAnalysis.mockReturnValue(new Promise<boolean>(resolve => { finish = resolve }))
    client.confirm.mockResolvedValue(true)
    await wrapper.find(`button[aria-label="${intel.analysisHistoryDelete}"]`).trigger('click')
    await flushPromises()
    expect(refresh.attributes('aria-disabled')).toBe('true')
    finish(true)
    await flushPromises()
    expect(refresh.attributes('aria-disabled')).toBeUndefined()
  })

  it('drops a compare result that finishes after the selection changed', async () => {
    const pending: Array<(r: unknown) => void> = []
    client.compareCode.mockImplementation(() => new Promise(resolve => { pending.push(resolve) }))
    const wrapper = mountPanel([entry('a1', 'a.py', 90), entry('a2', 'b.py', 55), entry('a3', 'c.py', 70)])
    const compare = () => wrapper.findAll('button').find(b => b.text().includes(intel.analysisCompareAction))!
    const [first, second] = wrapper.findAll('select')
    await first.setValue('a.py')
    await second.setValue('b.py')
    await compare().trigger('click')
    await second.setValue('c.py')
    await compare().trigger('click')
    pending[1]({ similarity_percent: 70, quality_change: 1 })
    await flushPromises()
    pending[0]({ similarity_percent: 10, quality_change: 2 })
    await flushPromises()
    expect(wrapper.text()).toContain('Similarity 70%')
    expect(wrapper.text()).not.toContain('Similarity 10%')
  })

  it('clears a finished comparison as soon as either pick changes', async () => {
    client.compareCode.mockResolvedValue({ similarity_percent: 80, quality_change: -5 })
    const wrapper = mountPanel([entry('a1', 'a.py', 90), entry('a2', 'b.py', 55), entry('a3', 'c.py', 70)])
    const [first, second] = wrapper.findAll('select')
    await first.setValue('a.py')
    await second.setValue('b.py')
    await wrapper.findAll('button').find(b => b.text().includes(intel.analysisCompareAction))!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Similarity 80%')
    await second.setValue('c.py')
    expect(wrapper.text()).not.toContain('Similarity 80%')
  })

  it('drops a comparison when the newest analysis of a picked file changes but the filenames do not', async () => {
    client.compareCode.mockResolvedValue({ similarity_percent: 80, quality_change: -5 })
    const wrapper = mountPanel([entry('a2', 'a.py', 90), entry('a1', 'a.py', 80), entry('b1', 'b.py', 55)])
    const [first, second] = wrapper.findAll('select')
    await first.setValue('a.py')
    await second.setValue('b.py')
    await wrapper.findAll('button').find(b => b.text().includes(intel.analysisCompareAction))!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Similarity 80%')
    const history = client.analysisHistory as { value: unknown[] }
    history.value = [entry('a1', 'a.py', 80), entry('b1', 'b.py', 55)]
    await flushPromises()
    expect(wrapper.text()).not.toContain('Similarity 80%')
    expect((wrapper.findAll('select')[0].element as HTMLSelectElement).value).toBe('a.py')
  })

  it('keeps a comparison when a refresh leaves both picked files newest analyses unchanged', async () => {
    client.compareCode.mockResolvedValue({ similarity_percent: 80, quality_change: -5 })
    const wrapper = mountPanel([entry('a2', 'a.py', 90), entry('a1', 'a.py', 80), entry('b1', 'b.py', 55)])
    const [first, second] = wrapper.findAll('select')
    await first.setValue('a.py')
    await second.setValue('b.py')
    await wrapper.findAll('button').find(b => b.text().includes(intel.analysisCompareAction))!.trigger('click')
    await flushPromises()
    const history = client.analysisHistory as { value: unknown[] }
    history.value = [entry('a2', 'a.py', 90), entry('b1', 'b.py', 55)]
    await flushPromises()
    expect(wrapper.text()).toContain('Similarity 80%')
  })

  it('reloads history and trends when a delete could not be confirmed', async () => {
    client.deleteAnalysis.mockResolvedValue(false)
    const wrapper = mountPanel([entry('a1', 'a.py', 90)])
    await flushPromises()
    client.getAnalysisHistory.mockClear()
    client.getTrends.mockClear()
    client.confirm.mockResolvedValueOnce(true)
    await wrapper.find(`button[aria-label="${intel.analysisHistoryDelete}"]`).trigger('click')
    await flushPromises()
    expect(client.getAnalysisHistory).toHaveBeenCalledTimes(1)
    expect(client.getTrends).toHaveBeenCalledTimes(1)
  })
})
