// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Sharing an entry (#22023): offered to the owner and an admin only, and saved as the
// difference from what the server holds.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import KnowledgeEntryDialog from '@/components/knowledge/KnowledgeEntryDialog.vue'
import { useKnowledgeShare } from '../useKnowledgeShare'

const api = { getAccessInfo: vi.fn(), shareKnowledge: vi.fn(), unshareKnowledge: vi.fn() }
const user = { isAdmin: false }

vi.mock('@/composables/useKnowledgeCollaboration', () => ({ useKnowledgeCollaboration: () => api }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => user }))

const info = (canShare: boolean, visibility = 'shared') => ({
  fact_id: 'f1', can_share: canShare, visibility, shared_with: ['u1'], group_ids: ['g1'],
})

async function shown(canShare: boolean, visibility?: string) {
  api.getAccessInfo.mockResolvedValue(info(canShare, visibility))
  const id = ref<string | null>(null)
  const share = useKnowledgeShare(() => id.value)
  id.value = 'f1'
  await nextTick()
  await flushPromises()
  return share
}

beforeEach(() => {
  vi.clearAllMocks()
  user.isAdmin = false
})

describe('useKnowledgeShare', () => {
  it('offers sharing to the owner and to an admin, and to nobody else', async () => {
    expect((await shown(true)).mayShare.value).toBe(true)
    expect((await shown(false)).mayShare.value).toBe(false)
    user.isAdmin = true
    expect((await shown(false)).mayShare.value).toBe(true)
  })

  it('says so, and offers nothing, when the access cannot be read', async () => {
    api.getAccessInfo.mockRejectedValue(new Error('503'))
    const id = ref<string | null>(null)
    const share = useKnowledgeShare(() => id.value)
    id.value = 'f1'
    await nextTick()
    await flushPromises()
    expect(share.accessUnread.value).toBe(true)
    expect(share.mayShare.value).toBe(false)
  })

  it('keeps the dialog and its message when a failed save cannot be read back', async () => {
    const share = await shown(true)
    share.isOpen.value = true
    api.shareKnowledge.mockRejectedValue(new Error('500'))
    api.getAccessInfo.mockRejectedValue(new Error('503'))
    await share.save(['u1', 'u2'], ['g1'])
    expect(share.access.value?.fact_id).toBe('f1')
    expect([share.isOpen.value, share.saveFailed.value]).toEqual([true, true])
  })

  it('reads again before a second try, so a name the first one did add can be removed', async () => {
    const share = await shown(true)
    share.isOpen.value = true
    api.unshareKnowledge.mockRejectedValueOnce(new Error('500'))
    api.getAccessInfo.mockRejectedValueOnce(new Error('503'))
    await share.save(['u2'], ['g1'])
    expect([share.saveFailed.value, share.accessUnread.value, share.saving.value]).toEqual([true, true, false])

    api.getAccessInfo.mockResolvedValue({ ...info(true), shared_with: ['u1', 'u2'] })
    await share.save(['u1'], ['g1'])
    expect(api.unshareKnowledge).toHaveBeenLastCalledWith('f1', 'u2', 'user')
    expect(share.isOpen.value).toBe(false)
  })

  it('writes nothing while who may see the entry cannot be read', async () => {
    const share = await shown(true)
    share.isOpen.value = true
    api.shareKnowledge.mockRejectedValue(new Error('500'))
    api.getAccessInfo.mockRejectedValue(new Error('503'))
    await share.save(['u1', 'u2'], ['g1'])
    await share.save(['u1', 'u2'], ['g1'])
    expect(api.shareKnowledge).toHaveBeenCalledTimes(1)
    expect([share.isOpen.value, share.saveFailed.value]).toEqual([true, true])
  })

  it('holds only the lists the visibility puts in force', async () => {
    expect((await shown(true, 'group')).access.value).toMatchObject({ shared_with: [], group_ids: ['g1'] })
    expect((await shown(true, 'organization')).access.value).toMatchObject({ shared_with: [], group_ids: [] })
  })

  it('does not carry the outcome of a save over to another entry', async () => {
    api.getAccessInfo.mockResolvedValue(info(true))
    const id = ref<string | null>(null)
    const share = useKnowledgeShare(() => id.value)
    id.value = 'f1'
    await nextTick()
    await flushPromises()
    let refuse: (error: Error) => void = () => {}
    api.shareKnowledge.mockReturnValue(new Promise((_, reject) => (refuse = reject)))
    const saving = share.save(['u1', 'u2'], ['g1'])
    id.value = 'f2'
    await nextTick()
    refuse(new Error('403'))
    await saving
    expect([share.saving.value, share.saveFailed.value]).toEqual([false, false])
  })

  it('shares the added names and unshares the removed ones', async () => {
    const share = await shown(true)
    share.isOpen.value = true
    await share.save(['u2'], ['g1'])
    expect(api.shareKnowledge).toHaveBeenCalledWith('f1', { user_ids: ['u2'], group_ids: [] })
    expect(api.unshareKnowledge.mock.calls).toEqual([['f1', 'u1', 'user']])
    expect(share.isOpen.value).toBe(false)
  })

  it('keeps the dialog open and says so when the write fails', async () => {
    const share = await shown(true)
    share.isOpen.value = true
    api.shareKnowledge.mockRejectedValue(new Error('403'))
    await share.save(['u1', 'u2'], ['g1'])
    expect(share.saveFailed.value).toBe(true)
    expect(share.isOpen.value).toBe(true)
  })
})

describe('KnowledgeEntryDialog Share action (#22023)', () => {
  const dialog = (mayShare: boolean) =>
    mount(KnowledgeEntryDialog, {
      attachTo: document.body,
      props: {
        modelValue: true,
        mode: 'view',
        entry: { id: 'f1', title: 't', content: 'c', tags: [], metadata: {}, category: 'c', type: 'document', source: 's', createdAt: new Date(), updatedAt: new Date() },
        categories: [],
        canSave: true,
        mayShare,
      },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })

  it('is there only when the server admits the user', async () => {
    const refused = dialog(false)
    await nextTick()
    expect(document.body.querySelector('.entry-share')).toBeNull()
    refused.unmount()
    const admitted = dialog(true)
    await nextTick()
    ;(document.body.querySelector('.entry-share') as HTMLButtonElement).click()
    expect(admitted.emitted('share')).toHaveLength(1)
    admitted.unmount()
  })
})
