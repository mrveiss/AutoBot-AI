// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #23405: the chat folder tree on the kit BaseTree — what could be done before, and the keyboard.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import userEvent from '@testing-library/user-event'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { get, post, put, del, confirm } = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn(), confirm: vi.fn(),
}))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post, put, delete: del }) }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import ChatFolderTree from '../ChatFolderTree.vue'
import { useFolderStore, type ChatFolder } from '@/stores/useFolderStore'
import type { ChatSession } from '@/stores/useChatStore'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const text = en.chat.folders

const folder = (id: string, over: Partial<ChatFolder> = {}): ChatFolder => ({
  id, name: id, parent_id: null, owner: 'u', pinned: false, archived: false, created_at: '',
  session_ids: [], session_count: 0, ...over,
})
const sessions = [{ id: 's1', title: 'First chat' }, { id: 's2', title: 'Second chat' }] as unknown as ChatSession[]

let store: ReturnType<typeof useFolderStore>
let wrapper: VueWrapper

function show(props: Record<string, unknown> = {}): void {
  wrapper = mount(ChatFolderTree, {
    attachTo: document.body,
    props: { sessions, currentSessionId: 's1', ...props },
    global: { plugins: [i18n] },
  })
}

const row = (key: string) => wrapper.find(`[data-tree-key="${key}"]`)
const rowEl = (key: string) => row(key).element as HTMLElement
/** A control of this row itself, not of a row nested under it. */
const own = (key: string, selector: string) => wrapper.find(`[data-tree-key="${key}"] > div ${selector}`)
const button = (key: string, label: string) => own(key, `button[aria-label="${label}"]`)
const nameInput = (key: string) => own(key, 'input')
const isOpen = (key: string) => row(key).attributes('aria-expanded') === 'true'

async function press(key: string, from: string): Promise<void> {
  rowEl(from).focus()
  await row(from).trigger('keydown', { key })
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  confirm.mockResolvedValue(true)
  del.mockResolvedValue({})
  put.mockImplementation((url: string, body: Partial<ChatFolder>) => {
    const id = url.split('/').pop() as string
    return Promise.resolve({ ...store.folders.find((f) => f.id === id), ...body })
  })
  post.mockImplementation((_url: string, body: { name: string; parent_id: string | null }) =>
    Promise.resolve(folder('new', body)),
  )
  store = useFolderStore()
  store.folders = [
    folder('work', { pinned: true, session_ids: ['s1'] }),
    folder('ideas', { session_ids: ['s2'] }),
    folder('sub', { parent_id: 'work' }),
    folder('deep', { parent_id: 'sub' }),
  ]
})

describe('ChatFolderTree structure and opening', () => {
  it('is a named tree with the pinned folder open and its folders before its chats', () => {
    show()
    expect(wrapper.get('[role="tree"]').attributes('aria-label')).toBe(text.folders)
    expect(wrapper.findAll('[role="treeitem"]').map((n) => n.attributes('data-tree-key'))).toEqual([
      'folder:work', 'folder:sub', 'session:work:s1', 'folder:ideas',
    ])
    expect(isOpen('folder:work')).toBe(true)
    expect(isOpen('folder:ideas')).toBe(false)
  })

  it('names a folder row by name and chat count, and leaves a chat row to its title', () => {
    store.folders.push(folder('empty'))
    show()
    expect(row('folder:work').attributes('aria-label')).toBe('work, 1')
    expect(row('folder:empty').attributes('aria-label')).toBe('empty')
    expect(row('session:work:s1').attributes('aria-label')).toBeUndefined()
    expect(row('session:work:s1').text()).toBe('First chat')
  })

  it('opens and closes on a row click, and remembers a child across closing its parent', async () => {
    show()
    await own('folder:sub', '.truncate').trigger('click')
    expect(isOpen('folder:sub')).toBe(true)
    await own('folder:work', '.truncate').trigger('click')
    expect(row('folder:sub').exists()).toBe(false)
    await own('folder:work', '.truncate').trigger('click')
    expect(isOpen('folder:sub')).toBe(true)
  })

  it('opens a chat from its row and keeps the highlight on the open chat', async () => {
    show()
    await own('session:work:s1', '.truncate').trigger('click')
    expect(wrapper.emitted('session-click')).toEqual([['s1']])
    await own('folder:ideas', '.truncate').trigger('click')
    expect(row('session:work:s1').attributes('aria-selected')).toBe('true')
    expect(row('folder:ideas').attributes('aria-selected')).toBe('false')
  })

  it('moves, opens and activates from the keyboard', async () => {
    show()
    await press('ArrowDown', 'folder:work')
    expect(document.activeElement).toBe(rowEl('folder:sub'))
    await press('ArrowRight', 'folder:ideas')
    expect(isOpen('folder:ideas')).toBe(true)
    await press('Enter', 'session:ideas:s2')
    expect(wrapper.emitted('session-click')).toEqual([['s2']])
    await press('Enter', 'folder:ideas')
    expect(isOpen('folder:ideas')).toBe(false)
  })
})

describe('ChatFolderTree rename', () => {
  async function startRename(): Promise<void> {
    await button('folder:ideas', text.rename).trigger('click')
    await flushPromises()
  }

  it('saves on Enter and hands focus back to the row', async () => {
    show()
    await startRename()
    expect(document.activeElement).toBe(nameInput('folder:ideas').element)
    await nameInput('folder:ideas').setValue('Plans')
    await nameInput('folder:ideas').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(put).toHaveBeenCalledWith('/api/chat/folders/ideas', { name: 'Plans' })
    expect(nameInput('folder:ideas').exists()).toBe(false)
    expect(document.activeElement).toBe(rowEl('folder:ideas'))
  })

  it.each(['Escape', 'blur'])('drops the new name on %s', async (way) => {
    show()
    await startRename()
    await nameInput('folder:ideas').setValue('Plans')
    if (way === 'blur') await nameInput('folder:ideas').trigger('blur')
    else await nameInput('folder:ideas').trigger('keydown', { key: way })
    expect(nameInput('folder:ideas').exists()).toBe(false)
    expect(put).not.toHaveBeenCalled()
  })

  it('hands focus back to the row after Escape', async () => {
    show()
    await startRename()
    await nameInput('folder:ideas').trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(document.activeElement).toBe(rowEl('folder:ideas'))
  })

  it('keeps focus on a row the new name moves', async () => {
    store.folders.push(folder('music'))
    show()
    await startRename()
    await nameInput('folder:ideas').setValue('zeta')
    await nameInput('folder:ideas').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    const roots = wrapper.findAll('[aria-level="1"]').map((n) => n.attributes('data-tree-key'))
    expect(roots).toEqual(['folder:work', 'folder:music', 'folder:ideas'])
    expect(document.activeElement).toBe(rowEl('folder:ideas'))
  })

  it('leaves focus alone when the field is left while the name is being saved', async () => {
    let reply: (value: ChatFolder) => void = () => {}
    put.mockReturnValue(new Promise<ChatFolder>((resolve) => { reply = resolve }))
    show()
    await startRename()
    await nameInput('folder:ideas').setValue('Plans')
    await nameInput('folder:ideas').trigger('keydown', { key: 'Enter' })
    ;(nameInput('folder:ideas').element as HTMLInputElement).blur()
    reply(folder('ideas', { name: 'Plans' }))
    await flushPromises()
    expect(document.activeElement).toBe(document.body)
  })

  it('does not save on the Enter that ends an input method composition', async () => {
    show()
    await startRename()
    await nameInput('folder:ideas').setValue('Plans')
    nameInput('folder:ideas').element.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }),
    )
    await flushPromises()
    expect(put).not.toHaveBeenCalled()
    expect(nameInput('folder:ideas').exists()).toBe(true)
  })

  it('keeps the keys typed in the field away from the tree', async () => {
    show()
    await startRename()
    for (const key of ['ArrowDown', 'ArrowRight', 'Home', ' ']) await nameInput('folder:ideas').trigger('keydown', { key })
    await nameInput('folder:ideas').trigger('click')
    expect(document.activeElement).toBe(nameInput('folder:ideas').element)
    expect(isOpen('folder:ideas')).toBe(false)
  })

  // The key is held while focus moves to the field, so its release lands there, as in a browser.
  it('stays open when the Rename button is pressed with Enter', async () => {
    show()
    const user = userEvent.setup()
    ;(button('folder:ideas', text.rename).element as HTMLElement).focus()
    await user.keyboard('{Enter>}')
    await flushPromises()
    expect(document.activeElement).toBe(nameInput('folder:ideas').element)
    await user.keyboard('{/Enter}')
    await flushPromises()
    expect(nameInput('folder:ideas').exists()).toBe(true)
  })
})

describe('ChatFolderTree actions', () => {
  it('pins from a button reached by keyboard, without opening the folder', async () => {
    show()
    const user = userEvent.setup()
    const pin = button('folder:ideas', text.pin)
    ;(pin.element as HTMLElement).focus()
    await user.keyboard('{Enter}')
    await flushPromises()
    expect(put).toHaveBeenCalledWith('/api/chat/folders/ideas', { pinned: true })
    expect(isOpen('folder:ideas')).toBe(false)
  })

  it('archives and, once confirmed, deletes', async () => {
    show()
    await button('folder:ideas', text.archive).trigger('click')
    expect(put).toHaveBeenCalledWith('/api/chat/folders/ideas', { archived: true })
    await button('folder:work', en.common.delete).trigger('click')
    await flushPromises()
    expect(del).toHaveBeenCalledWith('/api/chat/folders/work')
  })

  it('adds a subfolder in an opened folder, two levels down at most', async () => {
    show()
    await own('folder:sub', '.truncate').trigger('click')
    expect(row('folder:deep').exists()).toBe(true)
    expect(button('folder:sub', text.addSubfolder).exists()).toBe(true)
    expect(button('folder:deep', text.addSubfolder).exists()).toBe(false)
    await button('folder:ideas', text.addSubfolder).trigger('click')
    await flushPromises()
    expect(isOpen('folder:ideas')).toBe(true)
    await nameInput('folder:ideas').setValue('Drafts')
    await nameInput('folder:ideas').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/chat/folders', { name: 'Drafts', parent_id: 'ideas' })
  })

  const newFolder = () => wrapper.findAll('button').find((b) => b.text() === text.newFolder)!
  const rootField = () => wrapper.find(`input[placeholder="${text.folderName}"]`)

  it('creates a root folder and hands focus back to the New folder button', async () => {
    show()
    await newFolder().trigger('click')
    await flushPromises()
    await rootField().setValue('Travel')
    await rootField().trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/chat/folders', { name: 'Travel', parent_id: null })
    expect(document.activeElement).toBe(newFolder().element)
  })

  it('hands focus back after Escape, on the root field and on a subfolder field', async () => {
    show()
    await newFolder().trigger('click')
    await flushPromises()
    await rootField().trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(document.activeElement).toBe(newFolder().element)
    await button('folder:ideas', text.addSubfolder).trigger('click')
    await flushPromises()
    await nameInput('folder:ideas').trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(document.activeElement).toBe(rowEl('folder:ideas'))
  })

  it('keeps the field when the New folder button is pressed with Enter', async () => {
    show()
    const user = userEvent.setup()
    ;(newFolder().element as HTMLElement).focus()
    await user.keyboard('{Enter>}')
    await flushPromises()
    expect(document.activeElement).toBe(rootField().element)
    await user.keyboard('{/Enter}')
    await flushPromises()
    expect(rootField().exists()).toBe(true)
  })

  it('selects one row for a chat that sits in two folders, and arrows past both', async () => {
    store.folders = [folder('a', { pinned: true, session_ids: ['s1'] }), folder('b', { pinned: true, session_ids: ['s1'] })]
    show()
    const selected = wrapper.findAll('[aria-selected="true"]').map((n) => n.attributes('data-tree-key'))
    expect(selected).toEqual(['session:a:s1'])
    await press('ArrowDown', 'folder:b')
    expect(document.activeElement).toBe(rowEl('session:b:s1'))
  })

  it('leaves the create button out when asked to, and draws no empty tree', () => {
    show({ hideCreate: true, roots: [] })
    expect(wrapper.find('[role="tree"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain(text.newFolder)
  })
})
