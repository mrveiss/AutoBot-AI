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
  it('defines the unavailable label as an i18n key', () => {
    expect((en as Record<string, string>)['chat.modelPicker.unavailable']).toBe('unavailable')
  })

  it('labels an unavailable option and leaves available ones plain', () => {
    const w = mountPicker([
      { name: 'llama3.2:3b', provider: 'ollama', available: true },
      { name: 'claude-x', provider: 'bedrock', available: false },
    ])
    const texts = w.findAll('option').map((o) => o.text())
    expect(texts).toContain('llama3.2:3b · ollama')
    expect(texts).toContain('claude-x · bedrock (unavailable)')
  })
})
