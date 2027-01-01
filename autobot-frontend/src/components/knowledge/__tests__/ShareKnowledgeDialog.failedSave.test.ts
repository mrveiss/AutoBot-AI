// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// After a failed save (#22023) the dialog cannot trust that equal lists mean nothing to write.
// The dialog and `useKnowledgeShare` together, bound as the Manage screen binds them.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { useKnowledgeShare } from '@/composables/knowledge/useKnowledgeShare'
import ShareKnowledgeDialog from '../ShareKnowledgeDialog.vue'

const http = vi.hoisted(() => ({ call: vi.fn(), get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn() }))
const confirm = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: http }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: false }) }))

const people = [
  { id: 'u1', name: 'First Person', type: 'user' },
  { id: 'u2', name: 'Second Person', type: 'user' },
]
const holds = (...shared_with: string[]) => ({ fact_id: 'f1', can_share: true, visibility: 'shared', shared_with, group_ids: [] })
const down = () => Promise.reject(new Error('down'))

let share: ReturnType<typeof useKnowledgeShare>

const Screen = defineComponent({
  setup() {
    const id = ref<string | null>(null)
    share = useKnowledgeShare(() => id.value)
    id.value = 'f1'
    return () =>
      share.access.value &&
      h(ShareKnowledgeDialog, {
        isOpen: share.isOpen.value,
        factId: 'f1',
        factTitle: 't',
        currentUsers: share.access.value.shared_with,
        currentGroups: share.access.value.group_ids,
        visibility: share.access.value.visibility,
        saving: share.saving.value,
        saveFailed: share.saveFailed.value,
        stateUnknown: share.accessUnread.value,
        onClose: () => (share.isOpen.value = false),
        onSave: share.save,
      })
  },
})

const button = (screen: VueWrapper, label: string) => screen.findAll('button').find((b) => b.text() === label)!
const save = (screen: VueWrapper) => button(screen, en.knowledge.share.saveChanges)
const listed = (screen: VueWrapper) => screen.findAll('.access-name').map((n) => n.text())

async function add(screen: VueWrapper, name: string) {
  await screen.get('#share-search').setValue('person')
  await flushPromises()
  await screen.findAll('.search-result-item').find((b) => b.text().includes(name))!.trigger('click')
}

async function remove(screen: VueWrapper, name: string) {
  await screen.get(`.remove-button[aria-label="Remove access for ${name}"]`).trigger('click')
}

/** The server holds one person; the dialog is open on the entry. */
async function opened() {
  http.get.mockResolvedValue(holds('u1'))
  const screen = mount(Screen, {
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { teleport: true, Icon: true },
    },
  })
  await flushPromises()
  await share.open()
  await flushPromises()
  return screen
}

async function saveAndFail(screen: VueWrapper) {
  http.get.mockImplementation(down)
  await save(screen).trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.clearAllMocks()
  confirm.mockResolvedValue(false)
  http.call.mockResolvedValue({ users: people, available: true })
  http.post.mockResolvedValue({})
  http.delete.mockResolvedValue({})
})

describe('ShareKnowledgeDialog after a failed save (#22023)', () => {
  it('keeps Save and asks before closing when the edit back to the old list looks like no change', async () => {
    const screen = await opened()
    await add(screen, 'Second Person')
    await remove(screen, 'First Person')
    http.delete.mockImplementationOnce(down) // the add applies, the removal does not
    await saveAndFail(screen)
    await remove(screen, 'Second Person')
    await add(screen, 'First Person')

    expect(save(screen).attributes('disabled')).toBeUndefined()
    await button(screen, en.knowledge.share.cancel).trigger('click')
    await flushPromises()
    expect(confirm).toHaveBeenCalledOnce()
    expect(share.isOpen.value).toBe(true)

    http.get.mockResolvedValue(holds('u1', 'u2'))
    await save(screen).trigger('click')
    await flushPromises()
    expect(http.delete).toHaveBeenLastCalledWith(expect.stringContaining('/share/u2?entity_type=user'))
    expect(share.isOpen.value).toBe(false)
  })

  it('does the same when the write applied and only its answer failed', async () => {
    const screen = await opened()
    await add(screen, 'Second Person')
    http.post.mockImplementationOnce(down)
    await saveAndFail(screen)
    await remove(screen, 'Second Person')

    expect(save(screen).attributes('disabled')).toBeUndefined()
    await button(screen, en.knowledge.share.cancel).trigger('click')
    expect(confirm).toHaveBeenCalledOnce()
  })

  it('takes the failure message away while the next save runs', async () => {
    const screen = await opened()
    await add(screen, 'Second Person')
    http.post.mockImplementationOnce(down)
    await saveAndFail(screen)
    expect(screen.text()).toContain(en.knowledge.share.saveFailed)

    http.get.mockReturnValue(new Promise(() => {}))
    await save(screen).trigger('click')
    expect(screen.text()).toContain(en.knowledge.share.saving)
    expect(screen.text()).not.toContain(en.knowledge.share.saveFailed)
  })

  it('reads again before a reopened dialog shows', async () => {
    const screen = await opened()
    await add(screen, 'Second Person')
    http.post.mockImplementationOnce(down)
    await saveAndFail(screen)
    confirm.mockResolvedValue(true)
    await button(screen, en.knowledge.share.cancel).trigger('click')
    await flushPromises()

    http.get.mockResolvedValue(holds('u1', 'u2'))
    await share.open()
    await flushPromises()
    expect(listed(screen)).toEqual(['First Person', 'Second Person'])
    expect(save(screen).attributes('disabled')).toBeDefined()
  })

  it('waits for the same read when Share is pressed again before it answers', async () => {
    const screen = await opened()
    await add(screen, 'Second Person')
    http.post.mockImplementationOnce(down)
    await saveAndFail(screen)
    confirm.mockResolvedValue(true)
    await button(screen, en.knowledge.share.cancel).trigger('click')
    await flushPromises()

    let answer: (info: ReturnType<typeof holds>) => void = () => {}
    http.get.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    void share.open()
    void share.open()
    await flushPromises()
    expect(share.isOpen.value).toBe(false)

    answer(holds('u1', 'u2'))
    await flushPromises()
    expect(share.isOpen.value).toBe(true)
    expect(listed(screen)).toEqual(['First Person', 'Second Person'])
  })

  it('can neither be closed nor edited by the user while a save runs', async () => {
    const screen = await opened()
    await add(screen, 'Second Person')
    confirm.mockResolvedValue(true)
    http.post.mockReturnValue(new Promise(() => {}))
    await save(screen).trigger('click')

    expect(button(screen, en.knowledge.share.cancel).attributes('disabled')).toBeDefined()
    expect(screen.find('.aui-dialog-close').exists()).toBe(false)
    expect(screen.get('.remove-button').attributes('disabled')).toBeDefined()
    await screen.get('.aui-dialog-overlay').trigger('keydown.esc')
    await screen.get('.aui-dialog-overlay').trigger('click')
    await flushPromises()
    expect(confirm).not.toHaveBeenCalled()
    expect(share.isOpen.value).toBe(true)
  })
})
