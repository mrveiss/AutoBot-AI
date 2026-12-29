// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22349: each file action wired through the Chat files panel reaches `useConversationFiles` with the same
// arguments as the pre-split panel passed (file id, plus the file name or the new name where it took one).
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const { fns, rows } = vi.hoisted(() => ({ fns: {
  confirm: vi.fn(), previewFile: vi.fn(), downloadFile: vi.fn(), deleteFile: vi.fn(), renameFile: vi.fn(),
  copyFile: vi.fn(), getFileContent: vi.fn(), updateFileContent: vi.fn(), createFile: vi.fn(), setSort: vi.fn(),
  toggleFileSelection: vi.fn(), selectAllFiles: vi.fn(), deleteSelectedFiles: vi.fn(), uploadFiles: vi.fn(),
},
rows: [{ file_id: 'f1', filename: 'notes.txt', file_type: 'upload', mime_type: 'text/plain', size_bytes: 5 }],
}))

vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: fns.confirm }) }))
vi.mock('@/composables/useConversationFiles', async () => {
  const { ref } = await import('vue')
  const state = {
    stats: ref({ total_files: 1 }), loading: ref(false), error: ref(''), preview: ref(null), previewLoading: ref(false),
    uploadProgress: ref(0), hasFiles: ref(true), totalSizeFormatted: ref('5 B'), sortedFiles: ref(rows),
    searchQuery: ref(''), sortField: ref('name'), sortDirection: ref('asc'), selectedCount: ref(1),
    allSelected: ref(false), selectedFileIds: ref(new Set<string>()), closePreview: vi.fn(), resetForSession: vi.fn(),
    loadFiles: vi.fn(), clearError: vi.fn(), getFileIcon: () => 'file-alt', formatFileSize: () => '5 B',
    isPreviewable: () => true, isEditable: () => true,
  }
  return { useConversationFiles: () => ({ ...state, ...fns }) }
})
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string) => k, locale: { value: 'en' } }),
}))

import ChatFilePanel from '../ChatFilePanel.vue'
import ChatFilePanelItem from '../ChatFilePanelItem.vue'
import ChatFilePanelToolbar from '../ChatFilePanelToolbar.vue'

const mountPanel = async () => {
  const wrapper = mount(ChatFilePanel, {
    props: { sessionId: 's1' },
    attachTo: document.body,
    global: { mocks: { $t: (k: string) => k }, stubs: { Icon: true, EmptyState: true, BaseAlert: true } },
  })
  await flushPromises()
  return wrapper
}

describe('ChatFilePanel file actions (#22349)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    fns.confirm.mockResolvedValue(true)
    fns.getFileContent.mockResolvedValue('body')
    fns.createFile.mockResolvedValue(true)
    fns.updateFileContent.mockResolvedValue(true)
    document.body.innerHTML = ''
  })

  it('preview, download and select pass the file id (download also the name)', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="action-preview"] button').trigger('click')
    await wrapper.get('[data-testid="action-download"] button').trigger('click')
    wrapper.findComponent(ChatFilePanelItem).vm.$emit('select')
    expect(fns.previewFile).toHaveBeenCalledWith('f1')
    expect(fns.downloadFile).toHaveBeenCalledWith('f1', 'notes.txt')
    expect(fns.toggleFileSelection).toHaveBeenCalledWith('f1')
    wrapper.unmount()
  })

  it('delete confirms with the file name, then deletes by id; a refusal deletes nothing', async () => {
    const wrapper = await mountPanel()
    fns.confirm.mockResolvedValueOnce(false)
    await wrapper.get('[data-testid="action-delete"] button').trigger('click')
    await flushPromises()
    expect(fns.deleteFile).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="action-delete"] button').trigger('click')
    await flushPromises()
    expect(fns.confirm).toHaveBeenLastCalledWith({ title: 'common.confirm', message: 'chat.filePanel.confirmDelete' })
    expect(fns.deleteFile).toHaveBeenCalledWith('f1')
    wrapper.unmount()
  })

  it('rename and duplicate pass the file id (rename also the new name)', async () => {
    const wrapper = await mountPanel()
    const item = wrapper.findComponent(ChatFilePanelItem)
    item.vm.$emit('rename', 'plan.txt')
    item.vm.$emit('duplicate')
    expect(fns.renameFile).toHaveBeenCalledWith('f1', 'plan.txt')
    expect(fns.copyFile).toHaveBeenCalledWith('f1')
    wrapper.unmount()
  })

  it('edit loads the content by id and saving writes that id with the edited content', async () => {
    const wrapper = await mountPanel()
    wrapper.findComponent(ChatFilePanelItem).vm.$emit('edit')
    await flushPromises()
    expect(fns.getFileContent).toHaveBeenCalledWith('f1')
    const area = document.body.querySelector('textarea') as HTMLTextAreaElement
    area.value = 'new body'
    area.dispatchEvent(new Event('input'))
    ;(document.body.querySelector('[data-testid="editor-submit"]') as HTMLElement).click()
    await flushPromises()
    expect(fns.updateFileContent).toHaveBeenCalledWith('f1', 'new body')
    expect(document.body.querySelector('textarea')).toBeNull()
    wrapper.unmount()
  })

  it('the toolbar passes the clicked sort field and reaches select-all and bulk delete', async () => {
    const wrapper = await mountPanel()
    const bar = wrapper.findComponent(ChatFilePanelToolbar)
    bar.vm.$emit('sort', 'size')
    bar.vm.$emit('select-all')
    bar.vm.$emit('bulk-delete')
    await flushPromises()
    expect(fns.setSort).toHaveBeenCalledWith('size')
    expect(fns.selectAllFiles).toHaveBeenCalledTimes(1)
    expect(fns.deleteSelectedFiles).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('creating a file passes the typed name and content', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="new-file"] button').trigger('click')
    await flushPromises()
    const name = document.body.querySelector('[data-testid="editor-name"] input') as HTMLInputElement
    name.value = 'a.txt'
    name.dispatchEvent(new Event('input'))
    await flushPromises()
    ;(document.body.querySelector('[data-testid="editor-submit"]') as HTMLElement).click()
    await flushPromises()
    expect(fns.createFile).toHaveBeenCalledWith('a.txt', '')
    expect(document.body.querySelector('[data-testid="editor-name"]')).toBeNull()
    wrapper.unmount()
  })
})
