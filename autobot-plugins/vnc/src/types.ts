// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform

export interface VncHost {
  id: string
  name: string
  host: string
  port: number
  description?: string
  /**
   * noVNC client page URL, derived by the host app from config or the endpoint API (no literals here).
   * Absent when the app draws the desktop itself (VncViewer's `screen` slot with VncScreen).
   */
  url?: string
  /** The endpoint's websocket URL, as the API returned it; what a real connect opens. */
  websocketUrl?: string
  /** True when the client page may be embedded in an iframe; otherwise it opens in a new tab. */
  embeddable?: boolean
}

/** The part of noVNC's `RFB` client that VncScreen uses. */
export interface VncClient extends EventTarget {
  scaleViewport: boolean
  disconnect(): void
  sendCtrlAltDel(): void
  /** Without `down`, a press and a release. */
  sendKey(keysym: number, code: string | null, down?: boolean): void
  clipboardPasteFrom(text: string): void
}

export type VncClientClass = new (target: Element, channel: WebSocket, options?: { shared?: boolean }) => VncClient

/** Why a desktop's connection ended: the websocket's close code and reason, or the error that prevented it. */
export interface VncScreenClosed {
  code: number | null
  reason: string
  error?: unknown
}
