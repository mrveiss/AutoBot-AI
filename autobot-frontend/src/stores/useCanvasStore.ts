// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type { CanvasCell, CanvasDocument, ConflictState, CanvasWsMessage, RichPayload } from '@/types/canvas'
import {
  toCanvasCell,
  toCellCreate,
  toContentType,
  toSaveItem,
  toStreamState,
  type CellCreate,
  type CellSaveItem,
  type ServerCell,
} from '@/utils/canvasWire'

type HistoryEntry = { cells: CanvasCell[] }

export const useCanvasStore = defineStore('canvas', () => {
  const canvasId = ref<string | null>(null)
  const cells = ref<CanvasCell[]>([])
  const conflict = ref<ConflictState | null>(null)
  const isDirty = ref(false)
  const focusedCellId = ref<string | null>(null)

  const _history: HistoryEntry[] = []
  let _historyIndex = -1

  function _snapshot() {
    // Drop any forward (redo) states, then push post-edit state
    _history.splice(_historyIndex + 1)
    _history.push({ cells: cells.value.map(c => ({ ...c })) })
    _historyIndex = _history.length - 1
    if (_history.length > 100) { _history.shift(); _historyIndex-- }
  }

  // What the server is known to hold, per cell, and the cells made here that it does not have yet.
  const _saved = new Map<string, CellSaveItem>()
  const _localIds = new Set<string>()

  /** Whether the screen holds text of this cell that the server does not. */
  function _unsaved(cell: CanvasCell) {
    const saved = _saved.get(cell.id)
    if (!saved) return _localIds.has(cell.id)
    const now = toSaveItem(cell, saved.position)
    return now.content !== saved.content || now.type !== saved.type
  }

  /** Where a cell the server orders at *position* belongs on screen. */
  function _placeFor(position: number) {
    const after = cells.value.findIndex(c => (_saved.get(c.id)?.position ?? -1) > position)
    return after < 0 ? cells.value.length : after
  }

  /** Take a cell as the server holds it: on screen, as saved, and under any later undo or redo. */
  function _fromServer(fresh: CanvasCell) {
    const existing = cells.value.find(c => c.id === fresh.id)
    const was = _saved.get(fresh.id)?.position
    const position = fresh.position ?? was ?? cells.value.length
    // New here, or moved by someone else: it goes where the server orders it.
    if (!existing || (was !== undefined && was !== position)) {
      const others = cells.value.filter(c => c.id !== fresh.id)
      cells.value = others
      cells.value.splice(_placeFor(position), 0, existing ? Object.assign(existing, fresh) : { ...fresh })
    } else Object.assign(existing, fresh)
    _saved.set(fresh.id, toSaveItem(fresh, position))
    for (const entry of _history) entry.cells = entry.cells.map(c => (c.id === fresh.id ? { ...fresh } : c))
  }

  /** A cell the server discarded leaves the screen and the history, and nothing of it is written. */
  function _discard(cellId: string) {
    cells.value = cells.value.filter(c => c.id !== cellId)
    for (const entry of _history) entry.cells = entry.cells.filter(c => c.id !== cellId)
    _saved.delete(cellId)
  }

  function setCanvas(doc: CanvasDocument) {
    canvasId.value = doc.id
    cells.value = doc.cells.map(c => ({ ...c }))
    // Seed history with initial state so undo can return to it
    _history.length = 0
    _history.push({ cells: cells.value.map(c => ({ ...c })) })
    _historyIndex = 0
    _saved.clear()
    _localIds.clear()
    cells.value.forEach((c, i) => _saved.set(c.id, toSaveItem(c, c.position ?? i)))
    conflict.value = null
    focusedCellId.value = null
    isDirty.value = false
  }

  /** A `canvas_cell` event: the cell as it now is. Nothing of it needs saving. */
  function upsertStreamCell(
    msg: Pick<CanvasWsMessage, 'cellId' | 'seq' | 'content' | 'state' | 'owner' | 'type' | 'position' | 'rich_payload'>,
  ) {
    if (msg.state === 'cancelled') return _discard(msg.cellId)
    const existing = cells.value.find(c => c.id === msg.cellId)
    const now = new Date().toISOString()
    const fields = { content: msg.content, streamState: toStreamState(msg.state), seq: msg.seq, updatedAt: now }
    // A conflict copy exists only here: it is filled, and stays unsaved until the user takes it.
    if (_localIds.has(msg.cellId)) {
      if (existing) Object.assign(existing, fields)
      return
    }
    // Text not yet saved stays on screen; an older version than the one shown is dropped.
    if (existing && (_unsaved(existing) || msg.seq < existing.seq)) return
    const added = { id: msg.cellId, canvasId: canvasId.value ?? '', owner: msg.owner ?? 'agent', contentType: 'markdown' as const, createdAt: now }
    const sent = {
      ...(msg.type !== undefined && { contentType: toContentType(msg.type) }),
      ...(msg.position !== undefined && { position: msg.position }),
      ...(msg.rich_payload !== undefined && { richPayload: msg.rich_payload as RichPayload }),
    }
    _fromServer({ ...(existing ?? added), ...sent, ...fields })
  }

  /**
   * Take the agent's cells as the server holds them, after events may have been lost (#24556).
   * A cell the user owns, has unsaved text in, or is deciding a conflict on, keeps what is on screen.
   */
  function applyAgentCells(served: ServerCell[]) {
    for (const cell of served.filter(c => c.owner === 'agent' && c.id !== conflict.value?.cellId)) {
      if (cell.state === 'cancelled') {
        _discard(cell.id)
        continue
      }
      const existing = cells.value.find(c => c.id === cell.id)
      if (existing && (existing.owner !== 'agent' || _unsaved(existing))) continue
      _fromServer(toCanvasCell(cell, canvasId.value ?? ''))
    }
  }

  /**
   * What saving the document takes: the user's new cells, and saved cells that differ.
   * A cell keeps the server's position unless the order on screen needs another one.
   */
  function pendingWrites() {
    const created: Array<{ localId: string; request: CellCreate }> = []
    const changed: CellSaveItem[] = []
    let last = -1
    for (const cell of cells.value) {
      const saved = _saved.get(cell.id)
      if (!saved && !(_localIds.has(cell.id) && cell.owner === 'user')) continue
      const position = saved && saved.position > last ? saved.position : last + 1
      last = position
      if (!saved) created.push({ localId: cell.id, request: toCellCreate(cell, position) })
      else {
        const item = toSaveItem(cell, position)
        if (JSON.stringify(item) !== JSON.stringify(saved)) changed.push(item)
      }
    }
    return { created, changed }
  }

  function written(items: CellSaveItem[]) {
    items.forEach(item => _saved.set(item.id, item))
  }

  /** The server made *made* for the local cell: take its id and version everywhere. */
  function adopt(localId: string, made: Pick<ServerCell, 'id' | 'version'>, sent: CellCreate) {
    // The create event may have arrived first, and added the same cell under its server id.
    const renamed = (list: CanvasCell[]) =>
      list.filter(c => c.id !== made.id).map(c => (c.id === localId ? { ...c, id: made.id, seq: made.version } : c))
    cells.value = renamed(cells.value)
    for (const entry of _history) entry.cells = renamed(entry.cells)
    if (focusedCellId.value === localId) focusedCellId.value = made.id
    _localIds.delete(localId)
    _saved.set(made.id, { id: made.id, position: sent.position, content: sent.content, type: sent.type })
  }

  function updateCellContent(cellId: string, content: string) {
    const cell = cells.value.find(c => c.id === cellId)
    if (cell) {
      cell.content = content
      cell.updatedAt = new Date().toISOString()
      isDirty.value = true
      _snapshot()
    }
  }

  function deleteCell(cellId: string) {
    cells.value = cells.value.filter(c => c.id !== cellId)
    isDirty.value = true
    _snapshot()
  }

  function moveCell(cellId: string, direction: 'up' | 'down') {
    const idx = cells.value.findIndex(c => c.id === cellId)
    if (idx < 0) return
    const target = direction === 'up' ? idx - 1 : idx + 1
    if (target < 0 || target >= cells.value.length) return
    const tmp = cells.value[idx]
    cells.value[idx] = cells.value[target]
    cells.value[target] = tmp
    isDirty.value = true
    _snapshot()
  }

  function duplicateCell(cellId: string) {
    const idx = cells.value.findIndex(c => c.id === cellId)
    if (idx < 0) return
    const clone: CanvasCell = {
      ...cells.value[idx],
      id: `${cellId}-copy-${Date.now()}`,
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    }
    _localIds.add(clone.id)
    cells.value.splice(idx + 1, 0, clone)
    isDirty.value = true
    _snapshot()
  }

  function addCell(owner: 'user' | 'agent' = 'user') {
    const id = `cell-${crypto.randomUUID()}`
    _localIds.add(id)
    cells.value.push({
      // #17020: was `cell-${Date.now()}`. Millisecond resolution means two
      // cells created in the same tick share an id, and every lookup here is
      // by id -- `deleteCell`, `moveCell`, `upsertStreamCell`, the template's
      // `:key`. The collision surfaced in the conflict branch, which adds a
      // cell and then addresses "the last one": with a duplicate id it routed
      // the agent's delta straight back onto the cell the user was resolving,
      // which is the one thing that branch exists to prevent.
      //
      // `crypto.randomUUID()` matches the five existing call sites, including
      // the same shape at `useAppStore.ts:195`.
      id,
      canvasId: canvasId.value ?? '',
      owner,
      contentType: 'markdown',
      content: '',
      streamState: 'complete',
      seq: cells.value.length,
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    })
    isDirty.value = true
    _snapshot()
  }

  function triggerConflict(cellId: string, pausedAgentSeq: number) {
    const cell = cells.value.find(c => c.id === cellId)
    if (cell) cell.streamState = 'complete'
    conflict.value = { cellId, pausedAgentSeq }
  }

  function resolveConflict() {
    conflict.value = null
  }

  function undo() {
    if (_historyIndex <= 0) return
    _historyIndex--
    cells.value = _history[_historyIndex].cells.map(c => ({ ...c }))
    isDirty.value = true
  }

  function redo() {
    if (_historyIndex >= _history.length - 1) return
    _historyIndex++
    cells.value = _history[_historyIndex].cells.map(c => ({ ...c }))
    isDirty.value = true
  }

  function markSaved() {
    isDirty.value = false
  }

  function setFocusedCell(cellId: string | null) {
    focusedCellId.value = cellId
  }

  const canUndo = computed(() => _historyIndex > 0)
  const canRedo = computed(() => _historyIndex < _history.length - 1)
  const isEmpty = computed(() => cells.value.length === 0)

  return {
    canvasId, cells, conflict, isDirty, focusedCellId,
    canUndo, canRedo, isEmpty,
    setCanvas, upsertStreamCell, applyAgentCells, pendingWrites, written, adopt, updateCellContent,
    deleteCell, moveCell, duplicateCell, addCell,
    triggerConflict, resolveConflict, undo, redo, markSaved,
    setFocusedCell,
  }
})
