// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * BulkEditModal in scope mode, mounted with the real KnowledgeScopeSelector
 * (#747, #679, #24445, #24493).
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'
import apiClient from '@/utils/ApiClient'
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
  await flushPromises()
  return wrapper
}

const button = (wrapper: VueWrapper, text: string) => {
  const found = wrapper.findAll('button').find((b) => b.text() === text)
  if (!found) throw new Error(`no button "${text}"`)
  return found
}
const confirm = (wrapper: VueWrapper) => button(wrapper, en.knowledge.modals.bulkEdit.changeScope)
const scopeSelect = (wrapper: VueWrapper) => wrapper.find<HTMLSelectElement>('#scope-select')
const groupBoxes = (wrapper: VueWrapper) => wrapper.findAll('.group-item input')
const TEAMS = [
  { id: 'team-1', name: 'Platform' },
  { id: 'team-2', name: 'Research' },
]

describe('BulkEditModal with scope support', () => {
  let call: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    setActivePinia(createPinia())
    call = vi.spyOn(apiClient, 'call').mockResolvedValue(TEAMS as never)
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

  it("offers the user's own teams and confirms the ones ticked (#24493)", async () => {
    const wrapper = await openModal('scope')
    expect(call).toHaveBeenCalledWith('get', '/api/user-management/teams/my-teams')

    await scopeSelect(wrapper).setValue('group')
    expect(wrapper.findAll('.group-item').map((item) => item.text())).toEqual([
      'Platform',
      'Research',
    ])
    expect(confirm(wrapper).attributes('disabled')).toBeDefined()

    await groupBoxes(wrapper)[1].setValue(true)
    await confirm(wrapper).trigger('click')

    expect(wrapper.emitted('confirm')).toEqual([
      [{ mode: 'scope', value: { scope: 'group', groupIds: ['team-2'] } }],
    ])
  })

  it('sends no teams once the scope has moved off "group"', async () => {
    const wrapper = await openModal('scope')
    await scopeSelect(wrapper).setValue('group')
    await groupBoxes(wrapper)[0].setValue(true)
    await scopeSelect(wrapper).setValue('shared')
    await confirm(wrapper).trigger('click')

    expect(wrapper.emitted('confirm')).toEqual([
      [{ mode: 'scope', value: { scope: 'shared', groupIds: [] } }],
    ])
  })

  it('goes back to private with no teams ticked after cancel', async () => {
    const wrapper = await openModal('scope')
    await scopeSelect(wrapper).setValue('group')
    await groupBoxes(wrapper)[0].setValue(true)
    await button(wrapper, en.knowledge.modals.bulkEdit.cancel).trigger('click')

    expect(scopeSelect(wrapper).element.value).toBe('private')
    await scopeSelect(wrapper).setValue('group')
    expect(groupBoxes(wrapper).map((box) => (box.element as HTMLInputElement).checked)).toEqual([
      false,
      false,
    ])
  })

  it('says so, and offers no group, when the teams cannot be read', async () => {
    call.mockRejectedValue(new Error('unreachable'))
    const wrapper = await openModal('scope')

    expect(wrapper.find('[data-testid="bulk-scope-groups-failed"]').exists()).toBe(true)
    expect(scopeSelect(wrapper).find('option[value="group"]').exists()).toBe(false)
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
