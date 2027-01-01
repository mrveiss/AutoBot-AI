// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Opening a board card's item, and where focus goes on a board (#24517). Shared by the Kanban and sprint
// views. A card's controls are found by id (`data-row-control`): the card may have moved or been re-read
// since. A card that is gone leaves the board itself (`boardRoot`, which takes `tabindex="-1"`).
// A `?task=<id>` link opens that item on the board, as on the backlog: it is where a card title leads.
import { nextTick, ref } from 'vue'
import { useLatestRequest } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { useQueryTarget } from '@/composables/useQueryTarget'
import { TASK_QUERY_KEY, taskIdFromQuery } from '@/composables/workflow/workflowDeepLink'
import { createLogger } from '@/utils/debugUtils'
import type { WorkItem } from '@/views/llc/workItemTypes'

const logger = createLogger('useBoardCardPanel')

export function useBoardCardPanel() {
  const api = useApiClient()
  const boardRoot = ref<HTMLElement | null>(null)
  const detailItem = ref<WorkItem | null>(null)
  const detailLoading = ref(false)
  const detailError = ref<string | null>(null)
  let openerId: string | null = null
  const latest = useLatestRequest() // the newest open wins; a close ends the one still loading

  /**
   * #14044: the board only has a summary, so opening a card must fetch the item. Assigning the summary
   * to `detailItem` left every detail-only field blank.
   */
  async function openDetail(summary: { id: string }) {
    const mine = latest.begin()
    openerId = summary.id
    detailItem.value = null
    detailError.value = null
    detailLoading.value = true
    try {
      const item = await api.get<WorkItem>(`/api/llc/work-items/${encodeURIComponent(summary.id)}`)
      if (latest.isCurrent(mine)) detailItem.value = item
    } catch (err) {
      logger.error('Failed to load work item', err)
      if (latest.isCurrent(mine)) detailError.value = err instanceof Error ? err.message : String(err)
    } finally {
      if (latest.isCurrent(mine)) detailLoading.value = false
    }
  }

  useQueryTarget(TASK_QUERY_KEY, taskIdFromQuery, id => openDetail({ id }))

  function control(key: string): HTMLElement | null {
    return boardRoot.value?.querySelector<HTMLElement>(`[data-row-control="${key}"]`) ?? null
  }

  function focusControl(key: string) {
    control(key)?.focus()
  }

  function focusMoveControl(id: string) {
    focusControl(`move:${id}`)
  }

  async function closeDetail() {
    latest.invalidate()
    detailLoading.value = false
    const id = openerId
    openerId = null
    detailItem.value = null
    if (!id) return
    await nextTick()
    const target = control(`open:${id}`) ?? boardRoot.value
    target?.focus()
  }

  /** A card that changes column is drawn anew and focus drops to the page. Never takes it from elsewhere. */
  async function keepFocus(id: string) {
    await nextTick()
    if (document.activeElement !== document.body) return
    const target = control(`move:${id}`) ?? control(`open:${id}`) ?? boardRoot.value
    target?.focus()
  }

  return { boardRoot, detailItem, detailLoading, detailError, openDetail, closeDetail, focusControl, focusMoveControl, keepFocus }
}
