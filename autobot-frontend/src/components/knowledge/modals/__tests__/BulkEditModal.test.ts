// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * BulkEditModal in scope mode, mounted with the real KnowledgeScopeSelector
 * (#747, #679, #24445).
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'
import KnowledgeScopeSelector from '@/components/knowledge/KnowledgeScopeSelector.vue'
import BulkEditModal from '../BulkEditModal.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

const ENTRIES = [{ id: 'f1', title: 'First', category: 'docs', tags: ['a'] }]

async function openModal(mode: 'category' | 'scope'): Promise<VueWrapper> {
  const wrapper = mount(BulkEditModal, {
    props: { modelValue: false, mode, selectedEntries: ENTRIES },
    global: {
      plugins: [i18n],
      stubs: { Icon: true, BaseModal: { template: '<div><slot /><slot name="actions" /></div>' } },
    },
  })
  await wrapper.setProps({ modelValue: true })
  return wrapper
}

const button = (wrapper: VueWrapper, text: string) => {
  const found = wrapper.findAll('button').find((b) => b.text() === text)
  if (!found) throw new Error(`no button "${text}"`)
  return found
}
const confirm = (wrapper: VueWrapper) => button(wrapper, en.knowledge.modals.bulkEdit.changeScope)
const scopeSelect = (wrapper: VueWrapper) => wrapper.find<HTMLSelectElement>('#scope-select')

describe('BulkEditModal with scope support', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('shows the scope selector in scope mode only, starting at private', async () => {
    const wrapper = await openModal('scope')
    expect(wrapper.findComponent(KnowledgeScopeSelector).exists()).toBe(true)
    expect(scopeSelect(wrapper).element.value).toBe('private')

    expect((await openModal('category')).findComponent(KnowledgeScopeSelector).exists()).toBe(false)
  })

  it('confirms the private scope with no groups when nothing was changed', async () => {
    const wrapper = await openModal('scope')
    await confirm(wrapper).trigger('click')

    expect(wrapper.emitted('confirm')).toEqual([
      [{ mode: 'scope', value: { scope: 'private', groupIds: [] } }],
    ])
    expect(wrapper.emitted('update:modelValue')).toEqual([[false]])
  })

  it('confirms the scope and the groups chosen in the selector', async () => {
    const wrapper = await openModal('scope')
    await scopeSelect(wrapper).setValue('shared')
    wrapper
      .findComponent(KnowledgeScopeSelector)
      .vm.$emit('update:selectedGroupIds', ['team-1', 'team-2'])
    await confirm(wrapper).trigger('click')

    expect(wrapper.emitted('confirm')).toEqual([
      [{ mode: 'scope', value: { scope: 'shared', groupIds: ['team-1', 'team-2'] } }],
    ])
  })

  it('goes back to private with no groups after cancel', async () => {
    const wrapper = await openModal('scope')
    await scopeSelect(wrapper).setValue('shared')
    wrapper.findComponent(KnowledgeScopeSelector).vm.$emit('update:selectedGroupIds', ['team-1'])
    await button(wrapper, en.knowledge.modals.bulkEdit.cancel).trigger('click')

    expect(scopeSelect(wrapper).element.value).toBe('private')
    await confirm(wrapper).trigger('click')
    expect(wrapper.emitted('confirm')).toEqual([
      [{ mode: 'scope', value: { scope: 'private', groupIds: [] } }],
    ])
  })

  it('does not confirm while the chosen scope is empty', async () => {
    const wrapper = await openModal('scope')
    wrapper.findComponent(KnowledgeScopeSelector).vm.$emit('update:modelValue', '')
    await wrapper.vm.$nextTick()

    expect(confirm(wrapper).attributes('disabled')).toBeDefined()
    await confirm(wrapper).trigger('click')
    expect(wrapper.emitted('confirm')).toBeUndefined()
  })
})
