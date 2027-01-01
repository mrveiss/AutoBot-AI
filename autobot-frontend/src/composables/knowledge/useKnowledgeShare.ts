// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Sharing one knowledge entry (#22023): who may see it, whether this user may change that, and the
 * write `ShareKnowledgeDialog` asks for. The server admits the owner and an admin
 * (`authorize_fact_write`); `can_share` from the access route covers the owner only.
 */
import { computed, ref, watch } from 'vue'
import { useKnowledgeCollaboration, type AccessInfo } from '@/composables/useKnowledgeCollaboration'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { useUserStore } from '@/stores/useUserStore'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useKnowledgeShare')

type Api = ReturnType<typeof useKnowledgeCollaboration>

/** The same answer with only the lists the visibility puts in force (`lists_not_in_force`, #24137). */
function inForce(info: AccessInfo): AccessInfo {
  const people = info.visibility === 'shared'
  const teams = people || info.visibility === 'group'
  return { ...info, shared_with: people ? info.shared_with : [], group_ids: teams ? info.group_ids : [] }
}

/** Write the difference between what the server holds and the chosen lists. */
async function writeAccess(api: Api, before: AccessInfo, users: string[], groups: string[]): Promise<void> {
  const added = {
    user_ids: users.filter((id) => !before.shared_with.includes(id)),
    group_ids: groups.filter((id) => !before.group_ids.includes(id)),
  }
  if (added.user_ids.length || added.group_ids.length) await api.shareKnowledge(before.fact_id, added)
  for (const id of before.shared_with.filter((id) => !users.includes(id))) {
    await api.unshareKnowledge(before.fact_id, id, 'user')
  }
  for (const id of before.group_ids.filter((id) => !groups.includes(id))) {
    await api.unshareKnowledge(before.fact_id, id, 'group')
  }
}

/** `factId` is the entry on screen, or null when none is. */
export function useKnowledgeShare(factId: () => string | null) {
  const api = useKnowledgeCollaboration()
  const userStore = useUserStore()
  const request = useLatestRequest()
  const writes = useLatestRequest()
  const access = ref<AccessInfo | null>(null)
  const accessUnread = ref(false)
  const isOpen = ref(false)
  const saving = ref(false)
  const saveFailed = ref(false)
  const mayShare = computed(() => !!access.value && (access.value.can_share || userStore.isAdmin))

  /** The latest read while it runs, so that `open` can wait for it. */
  let reading: Promise<void> | null = null

  function load(): Promise<void> {
    const run = read()
    reading = run
    void run.finally(() => {
      if (reading === run) reading = null
    })
    return run
  }

  async function read(): Promise<void> {
    const id = factId()
    const mine = request.begin()
    accessUnread.value = false
    if (access.value?.fact_id !== id) access.value = null
    if (!id) return
    try {
      const info = await api.getAccessInfo(id)
      if (request.isCurrent(mine)) access.value = inForce(info)
    } catch (error) {
      logger.error('Failed to read who may see the entry:', error)
      if (!request.isCurrent(mine)) return
      // An open dialog stays, with its message, on what was last read; `open` reads again.
      if (!isOpen.value) access.value = null
      accessUnread.value = true
    }
  }

  /**
   * After a failed save or read the lists may be old, so they are read again before the dialog shows.
   * A read already running is waited for, however often Share is pressed: nothing is edited on old lists.
   */
  async function open(): Promise<void> {
    const id = factId()
    if (saveFailed.value || accessUnread.value) {
      saveFailed.value = false
      void load()
    }
    if (reading) {
      while (reading) await reading
      if (accessUnread.value || factId() !== id) return
    }
    isOpen.value = true
  }

  async function save(users: string[], groups: string[]): Promise<void> {
    if (!access.value || saving.value) return
    const mine = writes.begin()
    saving.value = true
    saveFailed.value = false
    // An earlier write may have been applied in part: compare with what the server holds now.
    if (accessUnread.value) await load()
    let failed = accessUnread.value
    if (!failed && access.value && writes.isCurrent(mine)) {
      try {
        await writeAccess(api, access.value, users, groups)
      } catch (error) {
        logger.error('Failed to change who may see the entry:', error)
        failed = true
      }
    }
    // The state belongs to the entry the write began with; another one may be on screen now.
    if (!writes.isCurrent(mine)) return
    saveFailed.value = failed
    if (!failed) isOpen.value = false
    await load()
    if (writes.isCurrent(mine)) saving.value = false
  }

  watch(factId, () => {
    writes.invalidate()
    isOpen.value = false
    saving.value = false
    saveFailed.value = false
    void load()
  })

  return { access, accessUnread, mayShare, isOpen, saving, saveFailed, load, open, save }
}
