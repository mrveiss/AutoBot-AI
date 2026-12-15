// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// ChatComposerModelPicker (#22896): an option flagged unavailable carries the i18n "unavailable" label.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import ChatComposerModelPicker from '../ChatComposerModelPicker.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const mountPicker = (models: { name: string; provider?: string; available?: boolean }[]) =>
  mount(ChatComposerModelPicker, { props: { modelValue: '', models }, global: { plugins: [i18n] } })

describe('ChatComposerModelPicker', () => {
  it('labels an unavailable option and leaves available ones plain', () => {
    const w = mountPicker([
      { name: 'llama3.2:3b', provider: 'ollama', available: true },
      { name: 'claude-x', provider: 'bedrock', available: false },
    ])
    const texts = w.findAll('option').map((o) => o.text())
    expect(texts).toContain('llama3.2:3b · ollama')
    expect(texts).toContain('claude-x · bedrock (unavailable)')
  })

  it('announces a localized notice, not the raw error, and links it to the select', () => {
    const w = mount(ChatComposerModelPicker, {
      props: { modelValue: '', models: [], error: 'Network Error' },
      global: { plugins: [i18n] },
    })
    const notice = w.get('[role="status"]')
    expect(notice.text()).toBe('Model list unavailable')
    expect(notice.classes()).toContain('sr-only')
    expect(w.get('select').attributes('aria-describedby')).toBe(notice.attributes('id'))
    expect(w.find('label').attributes('title')).toBe('Model list unavailable')
    expect(w.text()).not.toContain('Network Error')
  })

  it('renders no notice and no description link when there is no error', () => {
    const w = mountPicker([])
    expect(w.find('[role="status"]').exists()).toBe(false)
    expect(w.get('select').attributes('aria-describedby')).toBeUndefined()
  })
})
