// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The note under the two access fields used to say "Visible to all users Only visible to you" (#24010).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { BaseSelectMenu } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import { useKnowledgeUploadFeedback } from '@/composables/knowledge/useKnowledgeUploadFeedback'
import KnowledgeUploadText from './KnowledgeUploadText.vue'

const addTextDocument = vi.fn()
vi.mock('@/models/controllers', () => ({ useKnowledgeController: () => ({ addTextDocument }) }))

function mountForm() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  return mount(KnowledgeUploadText, {
    props: { feedback: useKnowledgeUploadFeedback() },
    global: { plugins: [pinia, i18n] },
  })
}

describe('KnowledgeUploadText', () => {
  beforeEach(() => addTextDocument.mockReset())

  it('explains both access fields and makes no claim about who can see this entry', () => {
    const text = mountForm().text()
    expect(text).toContain('Controls which users and systems can access this knowledge')
    expect(text).toContain('Controls who can discover and view this knowledge')
    expect(text).not.toMatch(/visible to/i)
  })

  it('sends both choices, and the same defaults again for the next entry (#24012)', async () => {
    addTextDocument.mockResolvedValue('d1')
    const wrapper = mountForm()
    for (const content of ['first', 'second']) {
      await wrapper.find('textarea').setValue(content)
      await wrapper.findAll('button').at(-1)!.trigger('click')
      await flushPromises()
    }
    expect(addTextDocument.mock.calls.map((call) => [call[0], call[4]])).toEqual([
      ['first', { access_level: 'user', visibility: 'private' }],
      ['second', { access_level: 'user', visibility: 'private' }],
    ])
  })

  it('leaves "Private" when the access level lets everyone read the entry (#24012)', async () => {
    addTextDocument.mockResolvedValue('d1')
    const wrapper = mountForm()
    const access = wrapper.findAllComponents(BaseSelectMenu).find((menu) => menu.props('modelValue') === 'user')!
    access.vm.$emit('update:modelValue', 'general')
    await wrapper.find('textarea').setValue('open')
    await wrapper.findAll('button').at(-1)!.trigger('click')
    await flushPromises()
    expect(addTextDocument.mock.lastCall?.[4]).toEqual({ access_level: 'general', visibility: 'system' })
  })
})
