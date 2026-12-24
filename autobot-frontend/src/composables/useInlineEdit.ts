// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref, type Ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useInlineEdit')

/**
 * Generic inline edit-on-blur composable (#9205).
 *
 * Manages the edit state for a list of items where a single item at a time
 * can be edited inline (e.g. double-click to edit, save on blur/enter).
 * `saveEdit` is a no-op when the value is unchanged, awaits the provided
 * `save` callback (where the caller performs the API call and any optimistic
 * store update) and closes the editor when that worked. After a failure the typed
 * text stays: in the open editor, or for the next `startEdit` of that item when
 * another one has been opened meanwhile. `cancelEdit` is the only way to drop it.
 *
 * @param getValue - extracts the current (pre-edit) string value from an item
 * @param save - persists the new value; rejections are caught, logged and kept in `unsaved`
 */
export function useInlineEdit<T extends { id: number }>(
  getValue: (item: T) => string,
  save: (item: T, value: string) => Promise<void>
) {
  const editingId: Ref<number | null> = ref(null)
  const editText = ref('')
  /** Text that could not be saved, by item id. */
  const unsaved = ref<Record<number, string>>({})
  /** The text of each save under way, and what was typed over it before the answer came. */
  const saving = new Map<number, string>()
  const queued = new Map<number, string>()

  function startEdit(item: T) {
    editingId.value = item.id
    editText.value = queued.get(item.id) ?? saving.get(item.id) ?? unsaved.value[item.id] ?? getValue(item)
  }

  function close(id: number) {
    delete unsaved.value[id]
    if (editingId.value === id) editingId.value = null
  }

  function cancelEdit() {
    if (editingId.value === null) return
    queued.delete(editingId.value)
    close(editingId.value)
  }

  async function saveEdit(item: T) {
    // Closing an editor blurs it, which must not save again.
    if (editingId.value !== item.id) return
    if (saving.has(item.id)) {
      queued.set(item.id, editText.value) // Enter is followed by a blur; newer text is saved after this one
      return
    }
    if (editText.value === getValue(item)) {
      close(item.id)
      return
    }
    await persist(item, editText.value)
  }

  async function persist(item: T, value: string) {
    let text = value
    try {
      for (;;) {
        saving.set(item.id, text)
        await save(item, text)
        const newer = queued.get(item.id)
        queued.delete(item.id)
        if (newer === undefined || newer === text) break
        text = newer
      }
      // Typed on without leaving the editor: keep it open with the newer text.
      if (editingId.value !== item.id || editText.value === text) close(item.id)
      else delete unsaved.value[item.id]
    } catch (err) {
      logger.error('Failed to save inline edit', err)
      unsaved.value[item.id] = queued.get(item.id) ?? text
    } finally {
      saving.delete(item.id)
      queued.delete(item.id)
    }
  }

  return {
    editingId,
    editText,
    unsaved,
    startEdit,
    cancelEdit,
    saveEdit,
  }
}
