// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * How the fleet noVNC tool reaches a desktop (#22144).
 *
 * The SLM relays a desktop on its own origin and lists only the relay's path, so the browser learns no node
 * address. The relay takes the sign-in from the `bearer` subprotocol alone: an address ends up in access logs.
 */

import { getEnvPositiveInt } from '@autobot/ui'
import type { VncClientClass } from '@autobot/vnc'
import { readSlmToken } from '@/utils/authStorage'

/** The relay's default wait for a node (`AUTOBOT_VNC_PROXY_CONNECT_TIMEOUT_S`), after which it says so (ms). */
export const VNC_RELAY_CONNECT_TIMEOUT_MS = 10_000
/** What the page waits on top of that, for the relay's answer and the desktop's handshake (ms). */
const VNC_CONNECT_MARGIN_MS = 5_000

/** How long the tool waits for a desktop to appear (ms): longer than the relay, whose answer it shows. */
export const VNC_CONNECT_TIMEOUT_MS: number = getEnvPositiveInt(
  import.meta.env,
  'VITE_VNC_CONNECT_TIMEOUT_MS',
  VNC_RELAY_CONNECT_TIMEOUT_MS + VNC_CONNECT_MARGIN_MS,
)

/** The full address of the relay path the SLM returned, on the origin this page came from. */
export function vncSocketUrl(path: string): string {
  const url = new URL(path, window.location.href)
  url.protocol = url.protocol.replace('http', 'ws')
  return url.href
}

/** Opens the SLM's relay to a desktop, signed in. Without a sign-in the relay answers with its own refusal. */
export function openVncSocket(path: string): WebSocket {
  const token = readSlmToken()
  return token ? new WebSocket(vncSocketUrl(path), ['bearer', token]) : new WebSocket(vncSocketUrl(path))
}

/** noVNC's client, loaded when the first desktop is opened. */
export async function loadVncClient(): Promise<VncClientClass> {
  return (await import('@novnc/novnc')).default
}

/** Translation keys for the relay's close codes (`api/vnc_proxy.py`). */
const CLOSED_TEXT: Record<number, string> = {
  4001: 'tools.admin.noVNCTool.closedSignIn',
  4003: 'tools.admin.noVNCTool.closedForbidden',
  4404: 'tools.admin.noVNCTool.closedNotFound',
  1011: 'tools.admin.noVNCTool.closedUnreachable',
  1013: 'tools.admin.noVNCTool.closedSessionUnchecked',
}

/** What to tell the user about a closed connection; *wasConnected* tells an ended session from a failed one. */
export function closedTextKey(code: number | null, wasConnected: boolean): string {
  const known = code === null ? undefined : CLOSED_TEXT[code]
  return known ?? (wasConnected ? 'tools.admin.noVNCTool.connectionLost' : 'tools.admin.noVNCTool.connectFailed')
}
