// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { computed, reactive, ref, type Ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import { ownValue } from '@autobot/ui'

const logger = createLogger('useInlineEdit')

/** Text the user typed that is not saved, by item id. */
export interface UnsavedText {
  id: number
  text: string
}

/**
 * Generic inline edit-on-blur composable (#9205).
 *
 * Manages the edit state for a list of items where a single item at a time
 * can be edited inline (e.g. double-click to edit, save on blur/enter).
 * `saveEdit` is a no-op when the value is unchanged, awaits the provided
 * `save` callback (where the caller performs the API call and any optimistic
 * store update) and closes the editor when that worked. After a failure the typed
 * text stays: in the open editor, or for the next `startEdit` of that item when
 * another one has been opened meanwhile. Only `cancelEdit`, `discard` and `discardAll` drop it.
 *
 * @param getValue - extracts the current (pre-edit) string value from an item
 * @param save - persists the new value; it also gets the text the edit began from, so that a server can refuse
 *   to write over somebody else's change. Rejections are caught, logged and kept in `unsaved`.
 */
export function useInlineEdit<T extends { id: number }>(
  getValue: (item: T) => string,
  save: (item: T, value: string, base: string) => Promise<void>
) {
  const editingId: Ref<number | null> = ref(null)
  const editText = ref('')
  /** Text that could not be saved, by item id. */
  const unsaved = ref<Record<number, string>>({})
  /** The text of each save under way, and what was typed over it before the answer came. */
  const saving = reactive(new Map<number, string>())
  const queued = reactive(new Map<number, string>())
  /** The text each edit began from. */
  const bases = reactive(new Map<number, string>())
  const running = new Set<Promise<void>>()

  const drafts = computed<UnsavedText[]>(() => {
    // Oldest first: text set aside while a save is under way is the newest one.
    const texts = new Map([...saving, ...queued])
    for (const [id, text] of Object.entries(unsaved.value)) texts.set(Number(id), text)
    const open = editingId.value
    if (open !== null && editText.value !== (texts.get(open) ?? bases.get(open))) texts.set(open, editText.value)
    return [...texts].map(([id, text]) => ({ id, text }))
  })
  const draftIds = computed(() => new Set(drafts.value.map((draft) => draft.id)))

  function startEdit(item: T) {
    if (!bases.has(item.id)) bases.set(item.id, getValue(item))
    editingId.value = item.id
    editText.value = ownValue(unsaved.value, item.id, queued.get(item.id)) ?? saving.get(item.id) ?? getValue(item)
  }

  function close(id: number) {
    delete unsaved.value[id]
    bases.delete(id)
    if (editingId.value === id) editingId.value = null
  }

  function cancelEdit() {
    if (editingId.value !== null) discard(editingId.value)
  }

  /** Close the editor and keep what was typed for the next `startEdit`, without saving it. */
  function setAside() {
    const id = editingId.value
    if (id === null) return
    if (draftIds.value.has(id)) unsaved.value[id] = editText.value
    else bases.delete(id)
    editingId.value = null
  }

  /** Let the next save of *id* start from the text its item has by then: the user has seen that it changed. */
  function rebase(id: number) {
    bases.delete(id)
  }

  /** Drop what was typed for one item. */
  function discard(id: number) {
    queued.delete(id)
    close(id)
  }

  function discardAll() {
    queued.clear()
    bases.clear()
    unsaved.value = {}
    editingId.value = null
  }

  /** Wait until no save is under way. */
  async function settle() {
    while (running.size) await Promise.all(running)
  }

  async function saveEdit(item: T) {
    // Closing an editor blurs it, which must not save again.
    if (editingId.value !== item.id) return
    if (saving.has(item.id)) {
      queued.set(item.id, editText.value) // Enter is followed by a blur; newer text is saved after this one
      delete unsaved.value[item.id]
      return
    }
    const untouched = editText.value === bases.get(item.id) && unsaved.value[item.id] === undefined
    if (untouched || editText.value === getValue(item)) {
      close(item.id)
      return
    }
    const work = persist(item, editText.value)
    running.add(work)
    await work
    running.delete(work)
  }

  async function persist(item: T, value: string) {
    let text = value
    let base = bases.get(item.id) ?? getValue(item)
    bases.set(item.id, base) // a failed save is tried again from this text, not from one nobody has seen
    delete unsaved.value[item.id]
    try {
      for (;;) {
        saving.set(item.id, text)
        await save(item, text, base)
        base = text
        bases.set(item.id, base)
        const newer = queued.get(item.id)
        queued.delete(item.id)
        if (newer === undefined || newer === text) break
        text = newer
      }
      // Newer text, still in the open editor or set aside during the save, stays.
      const typed = editingId.value === item.id ? editText.value : ownValue(unsaved.value, item.id, text)
      if (typed === text) close(item.id)
    } catch (err) {
      logger.error('Failed to save inline edit', err)
      unsaved.value[item.id] = ownValue(unsaved.value, item.id, queued.get(item.id) ?? text)
    } finally {
      saving.delete(item.id)
      queued.delete(item.id)
    }
  }

  return {
    editingId,
    editText,
    unsaved,
    drafts,
    draftIds,
    startEdit,
    cancelEdit,
    setAside,
    rebase,
    discard,
    discardAll,
    settle,
    saveEdit,
  }
}
