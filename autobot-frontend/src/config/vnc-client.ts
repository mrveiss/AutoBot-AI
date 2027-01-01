// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * noVNC client URL and probe settings for the chat Desktop (#22144).
 *
 * The live websockify runs --ssl-only, so the scheme defaults to https; the port
 * default is the SSOT `vnc.desktop.port`. Nothing here is a literal at a call site.
 */

import { getEnvPositiveInt } from '@autobot/ui'
import { getConfig } from '@/config/ssot-config'
import { VNC_CLIENT_PATH } from '@/config/vnc-client-path'

/** Picker id of AutoBot's own desktop VM; distinct from any /secrets host id. Mirrors api/vnc_host_target.py. */
export const DESKTOP_VM_HOST_ID = 'autobot-desktop-vm'

export { VNC_CLIENT_PATH }

/** Scheme noVNC is served on; websockify is --ssl-only. */
export const VNC_CLIENT_SCHEME: string = import.meta.env.VITE_VNC_CLIENT_SCHEME || 'https'

/** Query string that makes the embedded client connect on load. */
export const VNC_CLIENT_QUERY: string = import.meta.env.VITE_VNC_CLIENT_QUERY || 'autoconnect=true'

/** How long a reachability probe of a VNC host may take (ms). */
export const VNC_PROBE_TIMEOUT_MS: number = getEnvPositiveInt(import.meta.env, 'VITE_VNC_PROBE_TIMEOUT_MS', 5000)

/** How long the embedded desktop may take to load before the loading boundary times out (ms). */
export const VNC_LOAD_TIMEOUT_MS: number = getEnvPositiveInt(import.meta.env, 'VITE_VNC_LOAD_TIMEOUT_MS', 15000)

export interface VncClientHost {
  host: string
  /** The web (noVNC) port; a host's `vnc_port` is its raw VNC (RFB) port and never addresses this page (#24495). */
  novnc_port?: number | null
}

/** The TCP port range. */
export const PORT_MIN = 1
export const PORT_MAX = 65535

export function isPortNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= PORT_MIN && value <= PORT_MAX
}

/** A saved VNC host needs its raw port; its web port is optional. */
export function hostVncPortsValid(ports: { vnc_port: unknown; novnc_port: unknown }): boolean {
  return isPortNumber(ports.vnc_port) && (ports.novnc_port === null || isPortNumber(ports.novnc_port))
}

/** The two ports to store: a host that offers no VNC keeps a port it has, but never a value that is no port. */
export function storedVncPorts(host: { vnc_port: number | null; novnc_port: number | null; capabilities: string[] }) {
  const stored = (port: number | null): number | null =>
    host.capabilities.includes('vnc') || isPortNumber(port) ? port : null
  return { vnc_port: stored(host.vnc_port), novnc_port: stored(host.novnc_port) }
}

/** What `GET /api/vnc-proxy/desktop/endpoint` returns: the one desktop-VM address the page and the controls share. */
export interface DesktopVmEndpoint {
  host: string
  port: number
  /** The node at this address; the viewer names it with each control (#22311). */
  node_id?: string
}

/**
 * The picker entry for AutoBot's desktop VM. The address is the backend's resolved endpoint (the SLM's
 * registered VNC desktop node; there is no fallback, so no node means no entry): the same answer the controls use, so
 * there is no separate frontend guess of the host.
 */
export function desktopVmEntry(endpoint: DesktopVmEndpoint): { id: string; host: string; novnc_port: number; capabilities: string[] } {
  return { id: DESKTOP_VM_HOST_ID, host: endpoint.host, novnc_port: endpoint.port, capabilities: ['vnc'] }
}

/** noVNC web port for a host: its own web port when set, else the SSOT desktop web port. */
export function getVncClientPort(h: VncClientHost): number {
  return h.novnc_port || getConfig().vnc.desktop.port
}

/** A URL authority needs an IPv6 literal in brackets; hostnames, IPv4 and already-bracketed literals pass through. */
function urlHost(host: string): string {
  return host.includes(':') && !host.startsWith('[') ? `[${host}]` : host
}

/** Base URL (scheme, host, port) of a host's noVNC server. */
export function buildVncBaseUrl(h: VncClientHost): string {
  return `${VNC_CLIENT_SCHEME}://${urlHost(h.host)}:${getVncClientPort(h)}`
}

/** Full noVNC client URL for a host, autoconnecting. */
export function buildVncClientUrl(h: VncClientHost): string {
  return `${buildVncBaseUrl(h)}${VNC_CLIENT_PATH}?${VNC_CLIENT_QUERY}`
}
