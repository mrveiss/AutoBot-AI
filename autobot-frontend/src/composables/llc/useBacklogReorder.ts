// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Reordering the backlog (#10040, #24511). A drag and the row's up/down buttons go through one `reorder`, so
// both send the same full order to `POST /api/llc/companies/{id}/backlog/reorder` (#9861) and both roll back.
// On a filtered list "up" is what dragging onto the previous row SHOWN does: the item lands just before it.
import { ref, toRaw, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAnnounce } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import type { WorkItem } from '@/views/llc/workItemTypes'

const logger = createLogger('useBacklogReorder')

/**
 * `current` in the order `previous` had: the objects are the current ones, so a change made in place during
 * the save is kept. A row `previous` does not know stays at the index it has; a removed one stays removed.
 */
function restoreOrder(previous: WorkItem[], current: WorkItem[]): WorkItem[] {
  const byId = new Map(current.map(i => [i.id, i]))
  const known = new Set(previous.map(i => i.id))
  const restored = previous.flatMap(i => byId.get(i.id) ?? [])
  current.forEach((item, index) => {
    if (!known.has(item.id)) restored.splice(index, 0, item)
  })
  return restored
}

export function useBacklogReorder(
  companyId: Readonly<Ref<string>>,
  items: Ref<WorkItem[]>,
  visible: Readonly<Ref<WorkItem[]>>,
) {
  const api = useApiClient()
  const { t } = useI18n()
  const { announce } = useAnnounce()
  const isReordering = ref(false) // one at a time: a late failure must not roll back a newer order
  const reorderFailed = ref(false)

  /** Puts `movedId` where `targetId` is. True once the server has accepted the new order. */
  async function reorder(movedId: string, targetId: string): Promise<boolean> {
    if (isReordering.value || movedId === targetId) return false
    const fromIdx = items.value.findIndex(i => i.id === movedId)
    const toIdx = items.value.findIndex(i => i.id === targetId)
    if (fromIdx === -1 || toIdx === -1) return false

    const previous = [...items.value]
    const reordered = [...items.value]
    const [moved] = reordered.splice(fromIdx, 1)
    reordered.splice(toIdx, 0, moved)
    items.value = reordered
    return persist(reordered, previous)
  }

  // The backend assigns positions 0..n-1. On failure, revert so the UI never diverges from the server.
  async function persist(ordered: WorkItem[], previous: WorkItem[]): Promise<boolean> {
    const company = companyId.value
    isReordering.value = true
    reorderFailed.value = false
    try {
      await api.post(`/api/llc/companies/${company}/backlog/reorder`, { work_item_ids: ordered.map(i => i.id) })
      return company === companyId.value
    } catch (err) {
      logger.error('Backlog reorder failed; reverting order', err)
      if (company === companyId.value) reorderFailed.value = true
      // A list re-read meanwhile is the server's answer: the old order must not overwrite it.
      if (toRaw(items.value) === ordered) items.value = restoreOrder(previous, ordered)
      return false
    } finally {
      isReordering.value = false
    }
  }

  /** The row shown above (-1) or below (+1), if there is one. */
  function neighbour(id: string, step: -1 | 1): WorkItem | undefined {
    const index = visible.value.findIndex(i => i.id === id)
    return index === -1 ? undefined : visible.value[index + step]
  }

  /** One step among the rows shown, announced once the server has accepted it. */
  async function moveBy(item: WorkItem, step: -1 | 1): Promise<void> {
    const target = neighbour(item.id, step)
    if (!target || !(await reorder(item.id, target.id))) return
    const position = visible.value.findIndex(i => i.id === item.id) + 1
    if (position === 0) return
    announce(t('dashboardGrid.announce.moved', { name: item.title, position, total: visible.value.length }))
  }

  watch(companyId, () => {
    reorderFailed.value = false
  })

  return { isReordering, reorderFailed, reorder, neighbour, moveBy }
}
