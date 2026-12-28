// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #22021: the choice between the two views is the kit's segmented control.

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSegmented } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import SummariesPage from '../summaries/SummariesPage.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const SummarySearch = { name: 'SummarySearch', emits: ['drill-down'], template: '<div data-testid="search" />' }
const DrillDownViewer = { name: 'DrillDownViewer', props: ['summaryId'], template: '<div data-testid="drill" />' }

const page = () => mount(SummariesPage, { global: { plugins: [i18n], stubs: { SummarySearch, DrillDownViewer, DocumentOverview: true } } })

describe('SummariesPage views', () => {
  it('names the group and switches to the overview', async () => {
    const wrapper = page()
    const group = wrapper.getComponent(BaseSegmented)
    expect(group.attributes('aria-label')).toBe(en.knowledge.summaries.page.viewLabel)
    expect(wrapper.find('[data-testid="search"]').exists()).toBe(true)

    await group.get('input[value="overview"]').setValue()
    expect(wrapper.find('[data-testid="search"]').exists()).toBe(false)
    expect(wrapper.find('#doc-id').exists()).toBe(true)
  })

  it('leaves an open summary when a view is chosen', async () => {
    const wrapper = page()
    await wrapper.getComponent(SummarySearch).vm.$emit('drill-down', 's-1')
    expect(wrapper.find('[data-testid="drill"]').exists()).toBe(true)

    await wrapper.getComponent(BaseSegmented).get('input[value="overview"]').setValue()
    expect(wrapper.find('[data-testid="drill"]').exists()).toBe(false)
    expect(wrapper.find('#doc-id').exists()).toBe(true)
  })
})
