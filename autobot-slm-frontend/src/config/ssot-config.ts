// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Single Source of Truth Configuration for SLM Admin
 *
 * Centralized configuration for all infrastructure endpoints and settings.
 * All values support VITE_* environment variable overrides (#3049).
 */

import { getEnvPositiveInt } from '@autobot/ui'
import { SSOT_PORT_DEFAULTS as PORTS, SSOT_TLS_PORT_DEFAULTS as TLS_PORTS } from '@/types/_generated/ssotConstants'

export interface SLMConfig {
  httpProtocol: 'http' | 'https'
  apiBaseUrl: string
  wsProtocol: 'ws' | 'wss'
  wsBaseUrl: string
  vm: {
    main: string
    frontend: string
    npu: string
    redis: string
    ai: string
    browser: string
    slm: string
  }
  port: {
    backend: number
    frontend: number
    frontendServed: number
    slmApi: number
    grafana: number
    prometheus: number
    redis: number
    vnc: number
    ollama: number
    elasticsearch: number
    tlsFrontend: number
    tlsBackend: number
    tlsRedis: number
  }
}

// =============================================================================
// Environment Variable Helpers
// =============================================================================

/**
 * Get string environment variable with fallback.
 * Matches the pattern used in autobot-frontend ssot-config.ts.
 */
function getEnv(key: string, defaultValue: string): string {
  const value = import.meta.env[key]
  if (value === undefined || value === null || value === '') {
    return defaultValue
  }
  return String(value)
}

// Detect protocol from browser context
const isSecure = typeof window !== 'undefined' && window.location.protocol === 'https:'

// Build WebSocket URL using current host (nginx proxy handles routing)
// This ensures wss:// is used when page is served over https://
function getWsBaseUrl(): string {
  if (typeof window === 'undefined') return `ws://localhost:${PORTS.slm}`
  const wsProtocol = isSecure ? 'wss:' : 'ws:'
  // Use current host (nginx) - nginx proxies /api/ws to backend
  return `${wsProtocol}//${window.location.host}`
}

// =============================================================================
// Configuration Builder
// =============================================================================

// VM IP addresses — env var names match autobot-frontend convention (#3049)
const vm: SLMConfig['vm'] = {
  main: getEnv('VITE_BACKEND_HOST', ''),
  frontend: getEnv('VITE_FRONTEND_HOST', ''),
  npu: getEnv('VITE_NPU_WORKER_HOST', ''),
  redis: getEnv('VITE_REDIS_HOST', ''),
  ai: getEnv('VITE_AI_STACK_HOST', ''),
  browser: getEnv('VITE_BROWSER_HOST', ''),
  slm: getEnv('VITE_SLM_HOST', ''),
}

const config: SLMConfig = {
  httpProtocol: isSecure ? 'https' : 'http',
  // Use relative path - nginx proxies /api/ to backend
  apiBaseUrl: import.meta.env.VITE_API_URL || '',
  wsProtocol: isSecure ? 'wss' : 'ws',
  // Use current host - nginx proxies WebSocket connections
  wsBaseUrl: import.meta.env.VITE_WS_URL || getWsBaseUrl(),
  vm,
  port: {
    backend: getEnvPositiveInt(import.meta.env, 'VITE_BACKEND_PORT', PORTS.backend),
    frontend: getEnvPositiveInt(import.meta.env, 'VITE_FRONTEND_PORT', PORTS.frontend),
    // #20058: nginx's port on a nginx host, else the dev port
    frontendServed: getEnvPositiveInt(
      import.meta.env,
      'VITE_FRONTEND_SERVED_PORT',
      getEnvPositiveInt(import.meta.env, 'VITE_FRONTEND_PORT', PORTS.frontend),
    ),
    slmApi: getEnvPositiveInt(import.meta.env, 'VITE_SLM_PORT', PORTS.slm),
    grafana: getEnvPositiveInt(import.meta.env, 'VITE_GRAFANA_PORT', PORTS.grafana),
    prometheus: getEnvPositiveInt(import.meta.env, 'VITE_PROMETHEUS_PORT', PORTS.prometheus),
    redis: getEnvPositiveInt(import.meta.env, 'VITE_REDIS_PORT', PORTS.redis),
    // DORMANT: VNC replaced by screenshot panel (#1130); see #5136
    vnc: getEnvPositiveInt(import.meta.env, 'VITE_DESKTOP_VNC_PORT', PORTS.vnc),
    ollama: getEnvPositiveInt(import.meta.env, 'VITE_OLLAMA_PORT', PORTS.ollama),
    elasticsearch: getEnvPositiveInt(import.meta.env, 'VITE_ELASTICSEARCH_PORT', 9200),
    tlsFrontend: getEnvPositiveInt(import.meta.env, 'VITE_TLS_FRONTEND_PORT', TLS_PORTS.frontend_tls_port),
    tlsBackend: getEnvPositiveInt(import.meta.env, 'VITE_TLS_BACKEND_PORT', TLS_PORTS.backend_tls_port),
    tlsRedis: getEnvPositiveInt(import.meta.env, 'VITE_TLS_REDIS_PORT', TLS_PORTS.redis_tls_port),
  },
}

export function getConfig(): SLMConfig {
  return config
}

/**
 * Get the SLM API base path (#2829).
 *
 * Standalone SLM (separate host): VITE_API_URL is empty -> returns '/api'
 * Co-located with user frontend:  VITE_API_URL='/slm'  -> returns '/slm/api'
 *
 * All SLM composables should use this instead of hardcoding '/api'.
 */
export function getSlmApiBase(): string {
  const prefix = config.apiBaseUrl // '' or '/slm'
  return `${prefix}/api`
}

/**
 * Get Grafana URL for embedding dashboards
 * Uses the SLM Grafana via nginx proxy at /grafana/
 * Dashboards are provisioned from AutoBot/config/grafana/dashboards/
 */
export function getGrafanaUrl(): string {
  // Use relative path for nginx-proxied Grafana
  return '/grafana'
}

/**
 * Get Prometheus URL for direct queries
 * Uses the SLM Prometheus via nginx proxy at /prometheus/
 */
export function getPrometheusUrl(): string {
  // Use relative path for nginx-proxied Prometheus
  return '/prometheus'
}

/**
 * Get the main AutoBot backend URL for monitoring API
 * Uses nginx proxy at /autobot-api/ to avoid CORS issues
 */
export function getBackendUrl(): string {
  // Use relative path for nginx-proxied AutoBot backend
  return '/autobot-api'
}

/**
 * The user app's origin, for links to screens that live there (#20644: Batch Processing and Vision
 * moved from this console to the user app). With no frontend host configured the two apps share
 * one origin behind nginx, so the link is relative (''). Otherwise it is the frontend host on the
 * port nginx serves it on (`frontendServed`, #20058).
 */
export function getUserAppUrl(): string {
  if (!vm.frontend) return ''
  // URL drops the scheme's default port from `origin`, so no port number is written here.
  return new URL(`${config.httpProtocol}://${vm.frontend}:${config.port.frontendServed}`).origin
}

/** The screens that moved from this console to the user app (#20644), and their user-app paths. */
export const USER_APP_SCREEN_PATHS = { batch: '/batch', vision: '/vision' } as const
export type UserAppScreen = keyof typeof USER_APP_SCREEN_PATHS

/** The full user-app URL of a moved screen: the one place its path is written in this app. */
export function getUserAppScreenUrl(screen: UserAppScreen): string {
  return `${getUserAppUrl()}${USER_APP_SCREEN_PATHS[screen]}`
}

/*
 * #15227: `getHosts()` used to live here, returning a literal array of the
 * seven VMs the fleet happened to have when it was written. It is gone rather
 * than kept as a fallback: the SLM node registry is the fleet's definition,
 * and a second answer that cannot see an enrolled node is not a safety net —
 * it is the bug. Callers use the fleet store (`stores/fleet.ts`), which reads
 * `GET /api/nodes` and reports a failed read as a failed read.
 */

/**
 * Get VNC-enabled hosts with port configuration.
 * Returns empty -- VNC hosts are discovered dynamically via the SLM API
 * from nodes that have the 'vnc' role active (#2900).
 * DORMANT: VNC browser path replaced by screenshot panel (#1130). Preserved for #5136 re-integration.
 */
export function getVNCHosts(): Array<{ id: string; name: string; host: string; port: number; description: string }> {
  return []
}

/**
 * Get known hosts for log forwarding
 * Related to Issue #729 - SSOT for infrastructure hosts
 */
export function getKnownHosts(): Array<{ hostname: string; ip: string }> {
  return [
    { hostname: 'autobot-main', ip: config.vm.main },
    { hostname: 'autobot-frontend', ip: config.vm.frontend },
    { hostname: 'autobot-npu', ip: config.vm.npu },
    { hostname: 'autobot-redis', ip: config.vm.redis },
    { hostname: 'autobot-ai', ip: config.vm.ai },
    { hostname: 'autobot-browser', ip: config.vm.browser },
  ]
}

export default config
