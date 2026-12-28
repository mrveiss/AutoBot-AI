// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// useFileDrop -- the behaviour behind BaseDropZone (#22365): the drag state, the native file picker, and one
// check that dropped and picked files both pass. It hands the files over and never uploads anything.
//
// Only a drag that carries files counts. A dragged card, text or link is left alone, also not `preventDefault`-ed,
// so the boards that are reordered by dragging keep working around a zone.

import { computed, ref, toValue, type MaybeRefOrGetter } from 'vue'

export type FileRefusalReason = 'type' | 'size' | 'count'

export interface FileRefusal {
  file: File
  reason: FileRefusalReason
}

export interface UseFileDropOptions {
  /** As the `accept` attribute: `.csv`, `image/*`, `text/plain`, comma separated. Empty takes every type. */
  accept?: MaybeRefOrGetter<string | undefined>
  /** The largest size of one file, in bytes. */
  maxSize?: MaybeRefOrGetter<number | undefined>
  /** How many files one drop or one pick may bring. */
  maxFiles?: MaybeRefOrGetter<number | undefined>
  /** False takes one file, whatever `maxFiles` says. */
  multiple?: MaybeRefOrGetter<boolean | undefined>
  disabled?: MaybeRefOrGetter<boolean | undefined>
  onFiles?: (files: File[]) => void
  onRefused?: (refusals: FileRefusal[]) => void
}

/** Whether `file` is of a type that an `accept` list names. */
export function matchesAccept(file: File, accept: string | undefined): boolean {
  const wanted = (accept ?? '').split(',').map((entry) => entry.trim().toLowerCase()).filter(Boolean)
  if (wanted.length === 0) return true
  const name = file.name.toLowerCase()
  const type = file.type.toLowerCase()
  return wanted.some((entry) => {
    if (entry.startsWith('.')) return name.endsWith(entry)
    return entry.endsWith('/*') ? type.startsWith(entry.slice(0, -1)) : type === entry
  })
}

/** Whether a drag carries files from outside the page. */
const carriesFiles = (event: DragEvent): boolean => Array.from(event.dataTransfer?.types ?? []).includes('Files')

export function useFileDrop(options: UseFileDropOptions) {
  const fileInput = ref<HTMLInputElement | null>(null)
  // The pointer enters a child before it leaves the parent: counting both keeps the state steady over children.
  const depth = ref(0)
  const isDisabled = (): boolean => toValue(options.disabled) === true
  const takesMany = (): boolean => toValue(options.multiple) !== false
  const isOver = computed(() => depth.value > 0 && !isDisabled())

  function refusalOf(file: File, takenSoFar: number): FileRefusalReason | null {
    if (!matchesAccept(file, toValue(options.accept))) return 'type'
    if (file.size > (toValue(options.maxSize) ?? Infinity)) return 'size'
    const room = takesMany() ? (toValue(options.maxFiles) ?? Infinity) : 1
    return takenSoFar >= room ? 'count' : null
  }

  function receive(files: File[]): void {
    const accepted: File[] = []
    const refused: FileRefusal[] = []
    for (const file of files) {
      const reason = refusalOf(file, accepted.length)
      if (reason) refused.push({ file, reason })
      else accepted.push(file)
    }
    if (accepted.length > 0) options.onFiles?.(accepted)
    if (refused.length > 0) options.onRefused?.(refused)
  }

  function onDragenter(event: DragEvent): void {
    if (!carriesFiles(event)) return
    event.preventDefault()
    depth.value++
  }

  function onDragover(event: DragEvent): void {
    if (!carriesFiles(event)) return
    event.preventDefault() // also while disabled: the browser would open the file in place of the page
    if (event.dataTransfer) event.dataTransfer.dropEffect = isDisabled() ? 'none' : 'copy'
  }

  function onDragleave(event: DragEvent): void {
    if (!carriesFiles(event)) return
    // Entering something outside ends it, also when a child was removed under the pointer and never said it was left.
    // Without a related target (the pointer left the window, or an older browser) only the count knows.
    const entered = event.relatedTarget
    const outside = entered instanceof Node && !(event.currentTarget as Node).contains(entered)
    depth.value = outside ? 0 : Math.max(0, depth.value - 1)
  }

  function onDrop(event: DragEvent): void {
    if (!carriesFiles(event)) return
    event.preventDefault()
    depth.value = 0
    if (!isDisabled()) receive(Array.from(event.dataTransfer?.files ?? []))
  }

  /** The hidden input's change handler. The input is emptied, so the same file can be picked twice. */
  function onPick(event: Event): void {
    const input = event.target as HTMLInputElement
    const files = Array.from(input.files ?? [])
    input.value = ''
    if (!isDisabled()) receive(files)
  }

  /** Open the native file picker. */
  function open(): void {
    if (!isDisabled()) fileInput.value?.click()
  }

  const dropHandlers = { dragenter: onDragenter, dragover: onDragover, dragleave: onDragleave, drop: onDrop }
  return { fileInput, isOver, dropHandlers, onPick, open }
}
