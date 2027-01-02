// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the person has in front of them on each shown approval (#23882).
 *
 * A row is remembered as first shown. When polling, a live event or a refused decision replaces it
 * with other content, `changed` is true until the person says they have read it, so a decision never
 * carries a version that arrived behind their back.
 */
import { computed, nextTick, ref, watch } from 'vue'

interface VersionedRow {
  id: string
  content_version?: string | null
}

type Fields = Record<string, unknown>

/** The fields of a row a person decides on; `context` and `payload` are compared key by key. */
const CONTENT_FIELDS = ['title', 'description', 'type', 'approval_type', 'risk_tier', 'context', 'payload']

const isFields = (value: unknown): value is Fields => typeof value === 'object' && value !== null

/** JSON with the keys of every object in order, so the same content always gives the same text. */
const textOf = (value: unknown): string =>
  JSON.stringify(value ?? null, (_key, part: unknown) =>
    isFields(part) && !Array.isArray(part) ? Object.fromEntries(Object.entries(part).sort(([a], [b]) => (a < b ? -1 : 1))) : part,
  )
const same = (a: unknown, b: unknown): boolean => textOf(a) === textOf(b)

function differing(before: Fields, after: Fields): string[] {
  return CONTENT_FIELDS.flatMap((field) => {
    const a = before[field]
    const b = after[field]
    if (same(a, b)) return []
    if (!isFields(a) || !isFields(b)) return [field]
    const keys = [...new Set([...Object.keys(a), ...Object.keys(b)])]
    // A key that is only on one side is a change even when its value is null.
    return keys.filter((key) => Object.hasOwn(a, key) !== Object.hasOwn(b, key) || !same(a[key], b[key])).map((key) => `${field}.${key}`)
  })
}

/** After a refused decision: its button is switched off and would take the focus with it. */
export async function focusCard(elementId: string): Promise<void> {
  await nextTick()
  document.getElementById(elementId)?.focus()
}

export function useApprovalVersions(rows: () => VersionedRow[]) {
  const read = ref(new Map<string, VersionedRow>())

  function accept(row: VersionedRow): void {
    read.value.set(row.id, { ...row })
  }

  /** Which fields differ from the row the person last read. */
  function changedFields(row: VersionedRow): string[] {
    const before = read.value.get(row.id)
    return before ? differing(before as unknown as Fields, row as unknown as Fields) : []
  }

  /** Two versions that differ, or content that does: a backend may send no version at all. */
  function changed(row: VersionedRow): boolean {
    const before = read.value.get(row.id)
    if (!before) return false
    const { content_version: was } = before
    return Boolean(was && row.content_version && was !== row.content_version) || changedFields(row).length > 0
  }

  // An unchanged row is taken again, so a version that appears on the same content is the one sent.
  watch(rows, (list) => list.filter((row) => !changed(row)).forEach(accept), { immediate: true, deep: true })

  /** What a decision on this row sends. */
  const versionOf = (id: string): string | null | undefined => read.value.get(id)?.content_version

  return { accept, changed, changedFields, versionOf }
}

/**
 * Whether the page has to be reloaded before a refused decision can be taken: the request needs a
 * version and its row had none. Ends when the row comes with a new version or leaves the list.
 */
export function useReloadNotice(rows: () => VersionedRow[]) {
  const refused = ref(new Map<string, string | null>())

  const rowOf = (id: string): VersionedRow | undefined => rows().find((row) => row.id === id)

  function needReload(id: string): void {
    refused.value.set(id, rowOf(id)?.content_version ?? null)
  }

  function settle(): void {
    for (const [id, was] of refused.value) {
      const row = rowOf(id)
      if (!row || (row.content_version && row.content_version !== was)) refused.value.delete(id)
    }
  }
  watch(rows, settle, { deep: true })

  return { needReload, reloadNeeded: computed(() => refused.value.size > 0) }
}

/** Which rows have their details open, and which have had them open in this view. */
export function useApprovalDetails(versions: ReturnType<typeof useApprovalVersions>, onShow?: (id: string) => void) {
  const open = ref(new Set<string>())
  const opened = ref(new Set<string>())

  function show(id: string): void {
    open.value.add(id)
    opened.value.add(id)
    onShow?.(id)
  }

  /** A changed row stays open until it has been read. */
  const isOpen = (row: VersionedRow): boolean => open.value.has(row.id) || versions.changed(row)
  const isToggledOpen = (id: string): boolean => open.value.has(id)
  const wasOpened = (id: string): boolean => opened.value.has(id)

  function toggle(id: string): void {
    if (open.value.has(id)) open.value.delete(id)
    else show(id)
  }

  function read(row: VersionedRow): void {
    versions.accept(row)
    show(row.id)
  }

  return { isOpen, isToggledOpen, wasOpened, show, toggle, read }
}
