// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #24631: the order of a section's buttons, how one is off, and what they emit. */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { RESULT_TIMES_KEY, type ResultKey } from '@/composables/analytics/resultTimes'
import AnalyticsSectionHeader from '../AnalyticsSectionHeader.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

const mountIt = (props: Record<string, unknown> = {}) =>
  mount(AnalyticsSectionHeader, {
    props: { icon: 'bug', title: 'Title', ...props },
    slots: { actions: '<button class="own">Own</button>' },
    global: { plugins: [i18n], stubs: { Icon: true } },
  })

const labels = (w: ReturnType<typeof mountIt>) => w.findAll('button').map((b) => b.text())

describe('AnalyticsSectionHeader', () => {
  it('orders the buttons: the section own, Refresh, MD, JSON', () => {
    expect(labels(mountIt())).toEqual(['Own', 'Refresh', 'MD', 'JSON'])
  })

  it('keeps the buttons out of the heading', () => {
    expect(mountIt({ count: '(3)' }).find('h3 button').exists()).toBe(false)
  })

  it('emits refresh and the export format', async () => {
    const w = mountIt()
    for (const button of w.findAll('button')) await button.trigger('click')
    expect(w.emitted('refresh')).toHaveLength(1)
    expect(w.emitted('export')).toEqual([['md'], ['json']])
  })

  it('switches a button off with its reason as title and accessible description', () => {
    const w = mountIt({ exportReason: 'Nothing here', refreshReason: 'No source' })
    for (const [selector, reason] of [['.section-refresh-btn', 'No source'], ['.export-btn', 'Nothing here']]) {
      const button = w.get(selector)
      expect(button.attributes('aria-disabled')).toBe('true')
      expect(button.attributes('disabled')).toBeUndefined()
      expect(button.attributes('title')).toBe(reason)
      expect(w.get(`#${button.attributes('aria-describedby')}`).text()).toBe(reason)
    }
  })

  it('emits nothing from a button that is off', async () => {
    const w = mountIt({ exportReason: 'Nothing here', refreshReason: 'No source' })
    await w.get('.section-refresh-btn').trigger('click')
    for (const button of w.findAll('.export-btn')) await button.trigger('click')
    expect(w.emitted('refresh')).toBeUndefined()
    expect(w.emitted('export')).toBeUndefined()
  })

  it('leaves the buttons on when there is no reason', () => {
    const w = mountIt()
    expect(w.get('.section-refresh-btn').attributes('aria-disabled')).toBeUndefined()
    expect(w.get('.export-btn').attributes('aria-describedby')).toBeUndefined()
  })

  it('says when the result was made, and that the source was synced after it (#20491)', () => {
    const text = mountIt({ completedAt: '2027-01-02T13:05:00Z', stale: true }).find('[data-testid="result-time"]').text()

    expect(text).toContain('Result of ')
    expect(text).toContain('The source was synced after it.')
  })

  it('says nothing about a time it does not have, and names a newer run (#20491)', () => {
    const w = mountIt({ latestRun: 'running' })

    expect(w.find('[data-testid="result-time"]').exists()).toBe(false)
    expect(w.text()).toContain('A newer run is going.')
    expect(w.find('[data-testid="section-retry"]').exists()).toBe(false)
  })
  it('names no time when one of several lists has rows without a known time (#20491)', () => {
    const resultText = (untimed: boolean) =>
      mount(AnalyticsSectionHeader, {
        props: { icon: 'bug', title: 'Title', resultOf: ['security_findings', 'redis_findings'] },
        global: {
          plugins: [i18n],
          stubs: { Icon: true },
          provide: {
            [RESULT_TIMES_KEY as symbol]: (key: ResultKey) =>
              key === 'redis_findings' ? { untimed } : { completedAt: '2027-01-02T13:05:00Z' },
          },
        },
      }).find('[data-testid="result-time"]')

    expect(resultText(false).text()).toContain('Result of ')
    expect(resultText(true).exists()).toBe(false)
  })
})
