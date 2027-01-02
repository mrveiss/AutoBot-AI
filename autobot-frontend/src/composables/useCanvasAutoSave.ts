// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref, watch, computed, getCurrentScope, onScopeDispose } from 'vue'
import { createDateFormatter } from '@/utils/formatHelpers'
import { useCanvasStore } from '@/stores/useCanvasStore'
import { useDebounce } from '@/composables/useDebounce'
import { coalescedRead } from '@/utils/coalescedRead'
import { CANVAS_AUTOSAVE_DEBOUNCE_MS } from '@/constants/canvas'
import { createLogger } from '@/utils/debugUtils'
import type { AutoSaveStatus, CanvasCell } from '@/types/canvas'

/** The longest an unsaved edit waits: updates that keep arriving restart the debounce, not this. */
export const CANVAS_AUTOSAVE_MAX_WAIT_MS = 5000

const logger = createLogger('useCanvasAutoSave')
const formatClockMinutes = createDateFormatter({ kind: 'time', intl: { hour: '2-digit', minute: '2-digit' } })

/** `false` from *saveFn*: this document may not be written now, so nothing was saved. */
export function useCanvasAutoSave(
  saveFn: (canvasId: string, cells: CanvasCell[]) => Promise<boolean | void>
) {
  const store = useCanvasStore()
  const status = ref<AutoSaveStatus>('idle')
  const lastSavedAt = ref<string | undefined>()

  // The text of the unsaved document: every further edit changes it, so none is left behind.
  const pending = computed(() => (store.isDirty ? JSON.stringify(store.cells) : ''))
  const debounced = useDebounce(pending, CANVAS_AUTOSAVE_DEBOUNCE_MS)

  async function write() {
    const canvasId = store.canvasId
    if (!canvasId || !store.isDirty) return
    status.value = 'saving'
    try {
      const sent = JSON.stringify(store.cells)
      if ((await saveFn(canvasId, store.cells)) === false || store.canvasId !== canvasId) {
        status.value = 'idle'
        return
      }
      localStorage.setItem(`canvas:${canvasId}`, JSON.stringify({
        cells: store.cells,
        savedAt: new Date().toISOString(),
      }))
      // An edit made while the request was out is still to be written.
      if (JSON.stringify(store.cells) === sent) store.markSaved()
      status.value = 'saved'
      lastSavedAt.value = formatClockMinutes(new Date())
    } catch (err) {
      logger.error('Auto-save failed', err)
      status.value = 'error'
    }
  }

  const retry = coalescedRead(write) // one save at a time, one more for edits made during it

  watch(debounced, (text) => {
    if (text) retry()
  })

  let overdue: ReturnType<typeof setTimeout> | undefined
  function stopWaiting() {
    clearTimeout(overdue)
    overdue = undefined
  }
  watch(pending, (text) => {
    if (!text) return stopWaiting()
    overdue ??= setTimeout(() => {
      overdue = undefined
      retry()
    }, CANVAS_AUTOSAVE_MAX_WAIT_MS)
  })
  if (getCurrentScope()) onScopeDispose(stopWaiting)

  function loadFromLocalStorage(canvasId: string) {
    const raw = localStorage.getItem(`canvas:${canvasId}`)
    if (!raw) return null
    try { return JSON.parse(raw) } catch { return null }
  }

  return { status, lastSavedAt, loadFromLocalStorage, retry }
}
