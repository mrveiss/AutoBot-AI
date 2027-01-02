// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24631: a section keeps its last result while it loads again, and says a failure above it. */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import SectionStatus from '../SectionStatus.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const mountIt = (props: Record<string, unknown>) =>
  mount(SectionStatus, { props, slots: { default: '<p class="result">last result</p>' }, global: { plugins: [i18n] } })

const find = (w: ReturnType<typeof mountIt>, id: string) => w.find(`[data-testid="${id}"]`)

describe('SectionStatus (#24631)', () => {
  it.each([{ loading: true }, { error: 'boom' }])('takes the place of a section without a result: %o', (props) => {
    const w = mountIt(props)
    expect(w.find('.result').exists()).toBe(false)
  })

  it('keeps the result while it loads again, with no spinner', () => {
    const w = mountIt({ loading: true, hasContent: true })
    expect(w.find('.result').exists()).toBe(true)
    expect(find(w, 'section-loading').exists()).toBe(false)
  })

  it('says a failure above the result, with a retry', async () => {
    const w = mountIt({ error: 'boom', hasContent: true })
    expect(find(w, 'section-failed').text()).toContain('boom')
    expect(w.find('.result').exists()).toBe(true)
    await find(w, 'section-retry').trigger('click')
    expect(w.emitted('retry')).toHaveLength(1)
  })
})
