// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The canvas as `/api/canvas` sends and takes it, mapped to what the screen holds.
 *
 * The routes answer `{ canvas, cells }` with snake_case cells; the store holds `CanvasDocument`.
 */
import { ownValue } from '@autobot/ui'
import type { components } from '@/types/generated/api'
import type { CanvasCell, CanvasDocument, CellContentType, CellStreamState, RichPayload } from '@/types/canvas'

type Schemas = components['schemas']
export type ServerCanvas = Schemas['CanvasGetResponse']
export type ServerCell = Schemas['CellOut']
export type CellSaveItem = Schemas['CellAutosaveItem']
export type CellCreate = Schemas['CellCreateRequest']

/** The server's cell states the screen has no separate name for. */
const STREAM_STATES: Record<string, CellStreamState> = {
  queued: 'skeleton',
  skeleton: 'skeleton',
  streaming: 'partial',
  partial: 'partial',
  error: 'error',
}

export function toStreamState(state: string): CellStreamState {
  return ownValue(STREAM_STATES, state, 'complete')
}

export function toContentType(type: string): CellContentType {
  return type === 'text' ? 'markdown' : (type as CellContentType)
}

export function toCanvasCell(cell: ServerCell, canvasId: string): CanvasCell {
  return {
    id: cell.id,
    canvasId,
    owner: cell.owner === 'user' ? 'user' : 'agent',
    contentType: toContentType(cell.type),
    content: cell.content,
    streamState: toStreamState(cell.state),
    seq: cell.version,
    createdAt: cell.created_at,
    updatedAt: cell.updated_at,
    richPayload: (cell.rich_payload ?? null) as RichPayload,
    position: cell.position,
  }
}

/** The document of canvas *id*. A discarded (cancelled) cell is not shown. */
export function toDocument(reply: ServerCanvas, id: string): CanvasDocument {
  const cells = reply.cells.filter(c => c.state !== 'cancelled').map(c => toCanvasCell(c, id))
  return { id, title: reply.canvas.title, cells, version: reply.canvas.undo_cursor, updatedAt: reply.canvas.updated_at }
}

export function toSaveItem(cell: CanvasCell, position: number): CellSaveItem {
  const type = cell.contentType === 'markdown' ? 'text' : cell.contentType
  return { id: cell.id, position, content: cell.content, type }
}

export function toCellCreate(cell: CanvasCell, position: number): CellCreate {
  const { type, content } = toSaveItem(cell, position)
  return { type, content, position, rich_payload: cell.richPayload ?? null }
}
