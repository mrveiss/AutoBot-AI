// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The quality score and warnings count of the health strip, and the per-fact badge (#22027):
 * figures, could not be read, not assessed, and what a reader who is not an administrator gets.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'

import en from '@/i18n/locales/en.json'

vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn(), post: vi.fn() } }))

import ApiClient from '@/utils/ApiClient'
import KnowledgeContentViewer from '../KnowledgeContentViewer.vue'
import KnowledgeHealthSummary from '../KnowledgeHealthSummary.vue'

const i18n = () => createI18n({ legacy: false, locale: 'en', messages: { en } })

async function strip(answer: () => Promise<unknown>) {
  vi.mocked(ApiClient.get).mockImplementation(answer as typeof ApiClient.get)
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(KnowledgeHealthSummary, { global: { plugins: [pinia, i18n()] } })
  await flushPromises()
  return {
    score: wrapper.find('[data-testid="quality-score"] dd').text(),
    warnings: wrapper.find('[data-testid="quality-warnings"] dd').text(),
    all: wrapper.text(),
  }
}

describe('health strip quality figures (#22027)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows the score and the warnings count', async () => {
    const shown = await strip(async () => ({
      quality_status: 'ok',
      quality_score: 81.4,
      warnings_count: 4,
      total_facts: 12,
    }))

    expect([shown.score, shown.warnings]).toEqual(['81%', '4'])
    expect(shown.all).toContain(en.knowledge.healthSummary.totalFacts)
  })

  it('gives a reader the two figures and no zeroed totals', async () => {
    const shown = await strip(async () => ({ quality_status: 'ok', quality_score: 90, warnings_count: 0 }))

    expect([shown.score, shown.warnings]).toEqual(['90%', '0'])
    expect(shown.all).not.toContain(en.knowledge.healthSummary.totalFacts)
  })

  it.each([
    ['the server could not read them', async () => ({ quality_status: 'unavailable', quality_score: null })],
    ['the request fails', () => Promise.reject(new Error('down'))],
  ])('says unavailable, not a number, when %s', async (_name, answer) => {
    const shown = await strip(answer)

    const unavailable = en.knowledge.healthSummary.unavailable
    expect([shown.score, shown.warnings]).toEqual([unavailable, unavailable])
  })

  it('says not assessed when there is nothing to score', async () => {
    const shown = await strip(async () => ({ quality_status: 'ok', quality_score: null, warnings_count: 0 }))

    expect(shown.score).toBe(en.knowledge.healthSummary.notAssessed)
  })
})

describe('the quality badge of the fact open in the Browser (#22027)', () => {
  const badge = (metadata: Record<string, unknown>) =>
    mount(KnowledgeContentViewer, {
      props: { selectedFile: { id: 'f1', name: 'Relay', type: 'file' as const, metadata }, content: '' },
      global: { plugins: [i18n()], stubs: { Icon: true } },
    }).find('.quality-badge')

  it.each([
    [{ quality_score: 0.82, verification_status: 'unverified' }, '82%'],
    [{ quality_score: 0, verification_status: 'unverified' }, en.knowledge.qualityScore.notAssessed],
    [{ verification_status: 'unverified' }, en.knowledge.qualityScore.notAssessed],
    [{ quality_score: 0, verification_status: 'verified' }, '0%'],
    [{ metadata: { quality_score: 0.5 } }, '50%'],
  ])('reads %o as %s', (metadata, text) => {
    expect(badge(metadata).text()).toBe(text)
  })

  it.each([
    [{ quality_score: 0.82 }, en.knowledge.qualityScore.title.replace('{score}', '82')],
    [{}, `${en.knowledge.healthSummary.qualityScore}: ${en.knowledge.qualityScore.notAssessed}`],
  ])('tells a screen reader what the figure of %o is', (metadata, label) => {
    expect(badge(metadata).attributes('aria-label')).toBe(label)
  })
})
