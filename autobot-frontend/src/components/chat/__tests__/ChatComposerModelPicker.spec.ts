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

  describe('visible not-applied indicator (#23175)', () => {
    const mountWith = (props: Record<string, unknown>) =>
      mount(ChatComposerModelPicker, { props: { models: [], ...props } as never, global: { plugins: [i18n] } })
    const cue = en['chat.modelPicker.notApplied']

    it('shows a visible localized cue with error and a chosen model', () => {
      const w = mountWith({ modelValue: 'llama3.2:3b', error: 'Network Error' })
      const el = w.get('.text-xs')
      expect(el.text()).toBe(cue)
      expect(el.attributes('role')).toBeUndefined()
      expect(el.attributes('aria-hidden')).toBeUndefined()
      expect(w.get('[role="status"]').classes()).toContain('sr-only')
      expect(w.get('select').attributes('aria-describedby')).toContain(el.attributes('id'))
    })

    it('hides the cue with error and Auto (no choice)', () => {
      const w = mountWith({ modelValue: '', error: 'Network Error' })
      expect(w.text()).not.toContain(cue)
    })

    it('hides the cue with no error', () => {
      const w = mountWith({ modelValue: 'llama3.2:3b', error: null })
      expect(w.text()).not.toContain(cue)
    })

    it('clears the cue once the error clears', async () => {
      const w = mountWith({ modelValue: 'llama3.2:3b', error: 'Network Error' })
      expect(w.text()).toContain(cue)
      await w.setProps({ error: null })
      expect(w.text()).not.toContain(cue)
    })

    it('emits retry on focus only while the list is failed', async () => {
      const failed = mountWith({ modelValue: 'x', error: 'Network Error' })
      await failed.get('select').trigger('focus')
      expect(failed.emitted('retry')).toHaveLength(1)
      const ok = mountWith({ modelValue: 'x', error: null })
      await ok.get('select').trigger('focus')
      expect(ok.emitted('retry')).toBeUndefined()
    })
  })
})
