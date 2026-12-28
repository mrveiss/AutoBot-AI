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
import { useKnowledgeUploadFeedback, type UploadFeedback } from '@/composables/knowledge/useKnowledgeUploadFeedback'
import KnowledgeUploadText from './KnowledgeUploadText.vue'

const addTextDocument = vi.fn()
vi.mock('@/models/controllers', () => ({ useKnowledgeController: () => ({ addTextDocument }) }))

let feedback: UploadFeedback
function mountForm() {
  feedback = useKnowledgeUploadFeedback()
  const pinia = createPinia()
  setActivePinia(pinia)
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  return mount(KnowledgeUploadText, {
    props: { feedback },
    global: { plugins: [pinia, i18n] },
  })
}

describe('KnowledgeUploadText', () => {
  beforeEach(() => {
    addTextDocument.mockReset()
  })

  it('explains both access fields and makes no claim about who can see this entry', () => {
    const text = mountForm().text()
    expect(text).toContain('Controls which users and systems can access this knowledge')
    expect(text).toContain('Controls who can discover and view this knowledge')
    expect(text).not.toMatch(/visible to/i)
  })

  it('sends both choices, and the same defaults again for the next entry (#24012)', async () => {
    addTextDocument.mockResolvedValue({ success: true })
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
    addTextDocument.mockResolvedValue({ success: true })
    const wrapper = mountForm()
    const access = wrapper.findAllComponents(BaseSelectMenu).find((menu) => menu.props('modelValue') === 'user')!
    access.vm.$emit('update:modelValue', 'general')
    await wrapper.find('textarea').setValue('open')
    await wrapper.findAll('button').at(-1)!.trigger('click')
    await flushPromises()
    expect(addTextDocument.mock.lastCall?.[4]).toEqual({ access_level: 'general', visibility: 'system' })
  })

  it('goes back to "Private" with the access level, unless "System" was chosen (#24012)', async () => {
    addTextDocument.mockResolvedValue({ success: true })
    const wrapper = mountForm()
    const [, access, visibility] = wrapper.findAllComponents(BaseSelectMenu)
    const choose = async (menu: typeof access, value: string) => {
      menu.vm.$emit('update:modelValue', value)
      await flushPromises()
    }
    for (const level of ['general', 'autobot', 'user']) await choose(access, level)
    expect(visibility.props('modelValue')).toBe('private')
    await choose(access, 'general')
    for (const chosen of ['private', 'system']) await choose(visibility, chosen)
    await choose(access, 'user')
    expect(visibility.props('modelValue')).toBe('system')
  })

  it('says that the text is there already, and keeps what was typed (#24012)', async () => {
    addTextDocument.mockResolvedValue({ success: true, status: 'duplicate' })
    const wrapper = mountForm()
    await wrapper.find('textarea').setValue('again')
    await wrapper.findAll('button').at(-1)!.trigger('click')
    await flushPromises()
    expect(feedback.noticeMessage.value).toBe(en.knowledge.upload.alreadyStored)
    expect(feedback.successMessage.value).toBe('')
    expect(wrapper.find('textarea').element.value).toBe('again')
  })

  it('says how much of a long text is stored, and keeps it until the rest is stored too (#24026)', async () => {
    const inPart = { success: true, status: 'partial', chunks_stored: 3, chunks_total: 9 }
    addTextDocument.mockResolvedValueOnce({ ...inPart, reused_parts: 0 })
      .mockResolvedValueOnce({ ...inPart, reused_parts: 3 })
      .mockResolvedValueOnce({ success: true, status: 'success', chunks_stored: 9, chunks_total: 9, reused_parts: 3 })
    const wrapper = mountForm()
    await wrapper.find('textarea').setValue('long')
    const add = async () => {
      await wrapper.findAll('button').at(-1)!.trigger('click')
      await flushPromises()
      return [feedback.noticeMessage.value, feedback.successMessage.value, wrapper.find('textarea').element.value]
    }
    expect(await add()).toEqual([
      'Only a part of it is stored so far: at least 3 of 9 parts. Add it again to store the rest.', '', 'long',
    ])
    expect(await add()).toEqual([
      'Nothing new was stored this time. At least 3 of 9 parts are stored. Add it again to store the rest.', '', 'long',
    ])
    const [notice, success, text] = await add()
    expect([notice, text]).toEqual(['', ''])
    expect(success).toContain('Added.')
  })

  it('says how much of a long text was there already (#24012)', async () => {
    addTextDocument.mockResolvedValue({ success: true, reused_parts: 2 })
    const wrapper = mountForm()
    await wrapper.find('textarea').setValue('long')
    await wrapper.findAll('button').at(-1)!.trigger('click')
    await flushPromises()
    expect(feedback.successMessage.value).toBe('Added. 2 parts of it were already stored and keep the access they have.')
  })
})
