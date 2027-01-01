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
  const access = ref<AccessInfo | null>(null)
  const accessUnread = ref(false)
  const isOpen = ref(false)
  const saving = ref(false)
  const saveFailed = ref(false)
  const mayShare = computed(() => !!access.value && (access.value.can_share || userStore.isAdmin))

  async function load(): Promise<void> {
    const id = factId()
    const mine = request.begin()
    accessUnread.value = false
    if (access.value?.fact_id !== id) access.value = null
    if (!id) return
    try {
      const info = await api.getAccessInfo(id)
      if (request.isCurrent(mine)) access.value = info
    } catch (error) {
      logger.error('Failed to read who may see the entry:', error)
      if (!request.isCurrent(mine)) return
      access.value = null
      accessUnread.value = true
    }
  }

  async function save(users: string[], groups: string[]): Promise<void> {
    const before = access.value
    if (!before || saving.value) return
    saving.value = true
    saveFailed.value = false
    try {
      await writeAccess(api, before, users, groups)
      isOpen.value = false
    } catch (error) {
      logger.error('Failed to change who may see the entry:', error)
      saveFailed.value = true
    } finally {
      saving.value = false
    }
    // Read again after a failure too: a write may have been applied in part.
    await load()
  }

  watch(factId, () => {
    isOpen.value = false
    saveFailed.value = false
    void load()
  })

  return { access, accessUnread, mayShare, isOpen, saving, saveFailed, load, save }
}
