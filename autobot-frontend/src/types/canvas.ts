// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Streaming lifecycle state for an agent cell. */
export type CellStreamState = 'skeleton' | 'partial' | 'complete' | 'error'

/** Who owns a cell — determines visual treatment. */
export type CellOwner = 'agent' | 'user'

/** Cell type — phase 1 markdown only; chart/code show placeholder. */
export type CellContentType = 'markdown' | 'chart' | 'code' | 'image'

export interface ChartPayload {
  payloadType: 'vega-lite'
  specVersion: '5'
  spec: Record<string, unknown>
  executable?: boolean
}

export interface CodePayload {
  payloadType: 'code'
  code: string
  language?: string
  executable?: boolean
}

export type RichPayload = ChartPayload | CodePayload | null

export interface CanvasCell {
  id: string
  canvasId: string
  owner: CellOwner
  contentType: CellContentType
  content: string
  streamState: CellStreamState
  seq: number
  createdAt: string
  updatedAt: string
  richPayload?: RichPayload
  /** Where the server orders the cell; unset for one it does not have yet. */
  position?: number
}

export interface CanvasDocument {
  id: string
  title: string
  cells: CanvasCell[]
  version: number
  updatedAt: string
}

/** The payload of a `canvas_cell` event: one cell as it now is. */
export interface CanvasWsMessage {
  cellId: string
  seq: number
  /** The whole content of the cell as it is now, not a piece to add to it. */
  content: string
  /** The server's state name (`queued`, `streaming`, `committed`, ...). */
  state: string
  owner?: CellOwner
  /** The cell's own kind (`text`, `code`, ...), not the event's name. */
  type?: string
  position?: number
  rich_payload?: unknown
}

export type AutoSaveStatus = 'idle' | 'saving' | 'saved' | 'error'

export interface ConflictState {
  cellId: string
  pausedAgentSeq: number
}
