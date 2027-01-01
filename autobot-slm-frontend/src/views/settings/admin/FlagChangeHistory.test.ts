// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17813: the enforcement mode history, moved from the main app with its panel.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import type { HistoryEntry } from '@/composables/useFeatureFlagsApi'
import FlagChangeHistory from './FlagChangeHistory.vue'

const L = en.settings.featureFlags.changeHistory
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const history: HistoryEntry[] = [
  { timestamp: '2026-01-15T11:00:00Z', mode: 'enforced', changed_by: 'first' },
  { timestamp: '2026-01-08T12:00:00Z', mode: 'log_only', changed_by: '' },
]
const render = (entries: HistoryEntry[], loading = false) =>
  mount(FlagChangeHistory, { props: { history: entries, loading }, global: { plugins: [i18n] } })

describe('FlagChangeHistory (#17813)', () => {
  afterEach(() => vi.useRealTimers())

  it('says so when nothing has changed yet, and shows no legend', () => {
    const wrapper = render([])
    expect(wrapper.text()).toContain(L.noChanges)
    expect(wrapper.find('[data-testid="mode-legend"]').exists()).toBe(false)
  })

  it('shows each change with its mode, action, author and age', () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-01-15T12:00:00Z'))
    const wrapper = render(history)
    const items = wrapper.findAll('.aui-timeline__item')
    expect(items).toHaveLength(2)
    expect(items[0]?.classes()).toContain('aui-timeline__item--success')
    for (const text of [L.modeEnforced, L.actionEnforced, 'first', '1 hour ago']) expect(items[0]?.text()).toContain(text)
    for (const text of [L.actionLogOnly, L.system, '7 days ago']) expect(items[1]?.text()).toContain(text)
    expect(wrapper.findAll('[data-testid="mode-legend"] .aui-badge')).toHaveLength(3)
  })
})
