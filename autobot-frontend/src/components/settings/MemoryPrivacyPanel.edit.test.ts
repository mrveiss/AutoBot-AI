// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #18167: a memory the server can amend is edited through PUT; typed text survives a
// refusal and a reload.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import MemoryPrivacyPanel from './MemoryPrivacyPanel.vue'
import en from '@/i18n/locales/en.json'

const showToast = vi.fn()

vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast }) }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn(), delete: vi.fn(), put: vi.fn() } }))

import apiClient from '@/utils/ApiClient'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: en as Record<string, unknown> } })
const full = 'long text '.repeat(40)
const EDITABLE = {
  memory_id: 'autobot:session:s1:memory:note',
  store: 'working_memory',
  content: full.slice(0, 300),
  editable: true,
  editable_content: full,
  provenance: {},
  timestamp: '',
}
const FIXED = { memory_id: 'e1', store: 'graph', content: 'an entity', provenance: {}, timestamp: '' }

async function mountPanel(rows: object[] = [EDITABLE, FIXED]) {
  vi.mocked(apiClient.get).mockResolvedValue({ memories: rows })
  const wrapper = mount(MemoryPrivacyPanel, {
    attachTo: document.body,
    global: { plugins: [i18n], stubs: { Icon: { template: '<i />', props: ['name'] } } },
  })
  await flushPromises()
  return wrapper
}

async function typeEdit(text: string) {
  const wrapper = await mountPanel()
  await wrapper.find('[data-testid="memory-edit"]').trigger('click')
  await wrapper.find('textarea').setValue(text)
  return wrapper
}

const save = async (wrapper: Awaited<ReturnType<typeof mountPanel>>) => {
  await wrapper.find('[data-testid="memory-save"]').trigger('click')
  await flushPromises()
}

describe('MemoryPrivacyPanel edit (#18167)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('edits a short memory from the text it shows', async () => {
    const short = { ...EDITABLE, content: 'short note', editable_content: undefined }
    const wrapper = await mountPanel([short])
    await wrapper.find('[data-testid="memory-edit"]').trigger('click')

    expect(wrapper.find('textarea').element.value).toBe('short note')
  })

  it('moves focus to the text field, and back to Edit on cancel and on save', async () => {
    vi.mocked(apiClient.put).mockResolvedValue({ amended: true })
    const wrapper = await mountPanel()
    const edit = async () => {
      await wrapper.find('[data-testid="memory-edit"]').trigger('click')
      await flushPromises()
      expect(document.activeElement).toBe(wrapper.find('textarea').element)
    }
    const onEditButton = () =>
      expect(document.activeElement).toBe(wrapper.find('[data-testid="memory-edit"]').element)

    await edit()
    await wrapper.find('[data-testid="memory-cancel"]').trigger('click')
    await flushPromises()
    onEditButton()
    await edit()
    await save(wrapper)
    onEditButton()
    wrapper.unmount()
  })

  it('says a memory changed, keeps the typed text, and loads the new text on request', async () => {
    vi.mocked(apiClient.put).mockRejectedValue(new HttpError(409, 'changed'))
    const wrapper = await typeEdit('my correction')
    await save(wrapper)

    expect(wrapper.text()).toContain(en.settings.memoryPrivacy.amendConflict)
    expect(wrapper.find('textarea').element.value).toBe('my correction')

    const newer = { ...EDITABLE, content: 'newer text', editable_content: undefined }
    vi.mocked(apiClient.get).mockResolvedValue({ memories: [newer] })
    await wrapper.find('[data-testid="memory-load-new"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('textarea').element.value).toBe('newer text')
    expect(wrapper.text()).not.toContain(en.settings.memoryPrivacy.amendConflict)
  })

  it('offers edit only where the server can amend, starting from the whole text', async () => {
    const wrapper = await mountPanel()

    expect(wrapper.findAll('[data-testid="memory-edit"]')).toHaveLength(1)
    await wrapper.find('[data-testid="memory-edit"]').trigger('click')
    expect(wrapper.find('textarea').element.value).toBe(full)
  })

  it('sends the new text to the amend route and shows it saved', async () => {
    vi.mocked(apiClient.put).mockResolvedValue({ amended: true })
    const wrapper = await typeEdit('corrected')
    await save(wrapper)

    expect(apiClient.put).toHaveBeenCalledWith(
      `/api/memory/privacy/working_memory/${encodeURIComponent(EDITABLE.memory_id)}`,
      { content: 'corrected', previous_content: full },
    )
    expect(showToast).toHaveBeenCalledWith(en.settings.memoryPrivacy.amended, 'success')
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(wrapper.text()).toContain('corrected')
  })

  it('keeps the typed text and says so when the change is refused', async () => {
    vi.mocked(apiClient.put).mockRejectedValue(new HttpError(422, 'refused'))
    const wrapper = await typeEdit('my correction')
    await save(wrapper)

    expect(wrapper.find('textarea').element.value).toBe('my correction')
    expect(wrapper.text()).toContain(en.settings.memoryPrivacy.amendFailed)
  })

  it('keeps the typed text when a reload no longer lists the row', async () => {
    const wrapper = await typeEdit('still typing')
    vi.mocked(apiClient.get).mockResolvedValue({ memories: [FIXED] })
    const refresh = wrapper.findAll('button').find((b) => b.text().includes(en.settings.memoryPrivacy.refresh))
    await refresh!.trigger('click')
    await flushPromises()

    expect(wrapper.find('textarea').element.value).toBe('still typing')
  })

  it.each([422, 409])('puts focus back on the text field after a %i', async (status) => {
    vi.mocked(apiClient.put).mockRejectedValue(new HttpError(status, 'refused'))
    const wrapper = await typeEdit('my correction')
    ;(wrapper.find('[data-testid="memory-save"]').element as HTMLButtonElement).focus()
    await save(wrapper)

    expect(document.activeElement).toBe(wrapper.find('textarea').element)
    wrapper.unmount()
  })

  it.each([
    ['is gone', [FIXED]],
    ['can no longer be edited', [{ ...EDITABLE, editable: false }, FIXED]],
  ])('says so when the new text cannot be loaded because the memory %s', async (_case, rows) => {
    vi.mocked(apiClient.put).mockRejectedValue(new HttpError(409, 'changed'))
    const wrapper = await typeEdit('my correction')
    await save(wrapper)
    vi.mocked(apiClient.get).mockResolvedValue({ memories: rows })
    await wrapper.find('[data-testid="memory-load-new"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(en.settings.memoryPrivacy.amendGone)
    expect(wrapper.find('textarea').element.value).toBe('my correction')
  })
})
