// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21337 (edit is reached through the file card's More menu since #22349, so the card's `edit` is
// emitted directly): switching conversation closes an open edit dialog, so a save never sends the
// old draft to the new session. #24258: the same for the dialog of a new file, and a refused save keeps the draft.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const { get, put, post } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), post: vi.fn() }))

vi.mock('@/plugins/api', () => ({ useApiClient: () => typedApiStub({ get, put, post, rawRequest: vi.fn() }) }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }))
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string) => k, locale: { value: 'en' } }),
}))

import { typedApiStub } from '@/test/utils/typedApiStub'
import ChatFilePanel from '../ChatFilePanel.vue'
import ChatFilePanelItem from '../ChatFilePanelItem.vue'

const listing = {
  files: [{ file_id: 'f1', filename: 'notes.txt', original_filename: 'notes.txt', size: 5, mime_type: 'text/plain', uploaded_at: '2026-11-01T10:00:00Z', uploaded_by: 'alice' }],
  total_files: 1,
  total_size: 5,
}

const mountPanel = async () => {
  const wrapper = mount(ChatFilePanel, {
    props: { sessionId: 's1' },
    attachTo: document.body,
    global: { mocks: { $t: (k: string) => k }, stubs: { Icon: true, EmptyState: true } },
  })
  await flushPromises()
  return wrapper
}
const field = (testid: string) => document.body.querySelector(`[data-testid="${testid}"]`) as HTMLElement | null
const nameInput = () => document.body.querySelector('[data-testid="editor-name"] input') as HTMLInputElement | null
const contentText = () => (field('editor-content') as HTMLTextAreaElement | null)?.value
const type = async (el: HTMLElement | null, value: string) => {
  const input = el as HTMLInputElement | HTMLTextAreaElement
  input.value = value
  input.dispatchEvent(new Event('input'))
  await flushPromises()
}
const submit = async () => { field('editor-submit')!.click(); await flushPromises() }
const resetApi = () => {
  get.mockReset(); put.mockReset(); post.mockReset()
  get.mockImplementation(async (url: string) => (url.includes('/content') ? { content: 'draft' } : listing))
  document.body.innerHTML = ''
}

describe('ChatFilePanel drafts (#24258)', () => {
  beforeEach(resetApi)

  const openCreate = async (wrapper: Awaited<ReturnType<typeof mountPanel>>, name: string) => {
    await wrapper.get('[data-testid="new-file"] button').trigger('click')
    await flushPromises()
    await type(nameInput(), name)
    await type(field('editor-content'), 'my text')
  }

  it('closes the dialog for a new file on a session change, so its draft cannot reach the new session', async () => {
    const wrapper = await mountPanel()
    await openCreate(wrapper, 'a.txt')
    await wrapper.setProps({ sessionId: 's2' })
    await flushPromises()
    expect(nameInput()).toBeNull()
    expect(post).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('a refused new file keeps the dialog with its text and the reason; the next save that works closes it', async () => {
    const wrapper = await mountPanel()
    await openCreate(wrapper, 'a.txt')
    post.mockRejectedValueOnce(new Error('too large')).mockResolvedValueOnce({ success: true })
    await submit()
    expect(nameInput()?.value).toBe('a.txt')
    expect(contentText()).toBe('my text')
    expect(field('editor-error')?.textContent).toContain('too large')
    await submit()
    expect(nameInput()).toBeNull()
    wrapper.unmount()
  })

  it('a second Create while the first is on its way sends nothing and locks the draft', async () => {
    const wrapper = await mountPanel()
    let done: (v: unknown) => void = () => {}
    post.mockImplementationOnce(() => new Promise((r) => { done = r }))
    await openCreate(wrapper, 'a.txt')
    await submit()
    await submit()
    expect(post).toHaveBeenCalledTimes(1)
    expect(field('editor-content')?.hasAttribute('readonly')).toBe(true)
    done({ success: true })
    await flushPromises()
    expect(nameInput()).toBeNull()
    wrapper.unmount()
  })

  it('a refused edit keeps the dialog with the edited text and the reason', async () => {
    const wrapper = await mountPanel()
    wrapper.findComponent(ChatFilePanelItem).vm.$emit('edit')
    await flushPromises()
    await type(field('editor-content'), 'edited')
    put.mockRejectedValueOnce(new Error('offline'))
    await submit()
    expect(contentText()).toBe('edited')
    expect(field('editor-error')?.textContent).toContain('offline')
    wrapper.unmount()
  })

  it('a save that ends after the session changed closes no dialog of the new session', async () => {
    const wrapper = await mountPanel()
    let done: (v: unknown) => void = () => {}
    post.mockImplementationOnce(() => new Promise((r) => { done = r }))
    await openCreate(wrapper, 'a.txt')
    await submit()
    await wrapper.setProps({ sessionId: 's2' })
    await openCreate(wrapper, 'b.txt')
    done({ success: true })
    await flushPromises()
    expect(nameInput()?.value).toBe('b.txt')
    wrapper.unmount()
  })
})

describe('ChatFilePanel edit draft (#21337)', () => {
  beforeEach(resetApi)

  it('closes the edit dialog on a session change, so a save cannot reach the new session', async () => {
    const wrapper = mount(ChatFilePanel, {
      props: { sessionId: 's1' },
      attachTo: document.body,
      global: { mocks: { $t: (k: string) => k }, stubs: { Icon: true, EmptyState: true, BaseAlert: true } },
    })
    await flushPromises()
    wrapper.findComponent(ChatFilePanelItem).vm.$emit('edit')
    await flushPromises()
    expect(document.body.querySelector('textarea')).not.toBeNull()

    await wrapper.setProps({ sessionId: 's2' })
    await flushPromises()

    expect(document.body.querySelector('textarea')).toBeNull()
    expect(put).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('discards an edit response that lands after the session switched, so the editor stays closed', async () => {
    let release: (v: unknown) => void = () => {}
    get.mockImplementation((url: string) => (url.includes('/content')
      ? new Promise((r) => { release = r })
      : Promise.resolve(listing)))
    const wrapper = mount(ChatFilePanel, {
      props: { sessionId: 's1' },
      attachTo: document.body,
      global: { mocks: { $t: (k: string) => k }, stubs: { Icon: true, EmptyState: true, BaseAlert: true } },
    })
    await flushPromises()
    wrapper.findComponent(ChatFilePanelItem).vm.$emit('edit')
    await wrapper.setProps({ sessionId: 's2' })
    await flushPromises()

    release({ content: 'old session draft' })
    await flushPromises()

    expect(document.body.querySelector('textarea')).toBeNull()
    expect(put).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
