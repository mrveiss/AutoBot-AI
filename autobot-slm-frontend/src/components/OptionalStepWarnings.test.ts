// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import { createI18n } from 'vue-i18n'

import en from '@/locales/en.json'
import { noteSyncActions } from '@/composables/syncActions'
import OptionalStepWarnings from './OptionalStepWarnings.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

function row(category: string, success: boolean) {
  return {
    run_id: 'r1',
    node_id: 'n1',
    role_name: 'backend',
    category,
    label: `Step ${category}`,
    started_at: '2026-01-01T00:00:00Z',
    finished_at: '2026-01-01T00:00:01Z',
    success,
    output_tail: '',
    error: success ? null : 'exit 1',
  }
}

describe('OptionalStepWarnings', () => {
  it('shows only the optional steps that failed', () => {
    const actions = [row('optional', false), row('install', false), row('optional', true)]
    noteSyncActions({ actions })
    const wrapper = mount(OptionalStepWarnings, { global: { plugins: [i18n] } })

    const shown = wrapper.findAll('[data-testid="optional-step-warning"]')
    expect(shown).toHaveLength(1)
    expect(shown[0].text()).toContain('exit 1')
  })

  it('keeps a warning when a later sync answers without a record, and drops it when one answers with none', async () => {
    noteSyncActions({ actions: [row('optional', false)] })
    const wrapper = mount(OptionalStepWarnings, { global: { plugins: [i18n] } })

    noteSyncActions({ success: true })
    await nextTick()
    expect(wrapper.findAll('[data-testid="optional-step-warning"]')).toHaveLength(1)

    noteSyncActions({ actions: [] })
    await nextTick()
    expect(wrapper.findAll('[data-testid="optional-step-warning"]')).toHaveLength(0)
  })

  it("shows the warnings of a single-node sync, and drops them on the next sync's record", async () => {
    noteSyncActions({ success: true, warnings: ['WARNING: media libraries on n1'] })
    const wrapper = mount(OptionalStepWarnings, { global: { plugins: [i18n] } })
    expect(wrapper.get('[data-testid="sync-step-warning"]').text()).toContain('media libraries on n1')

    noteSyncActions({ actions: [] })
    await nextTick()
    expect(wrapper.findAll('[data-testid="sync-step-warning"]')).toHaveLength(0)
  })
})
