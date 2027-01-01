// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #12637: the CONTENT_REACH probe (#10932) of the main backend's public health aggregator.

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

const PROBE_NAME = 'content_reach'

/** One entry of `probes` in GET /system/health. */
interface HealthProbe {
  name: string
  status: string
  detail?: string
  data?: { sources?: unknown; live?: unknown }
}

export interface ContentReachHealth {
  status: string
  detail: string | undefined
  sources: Record<string, string[]>
  live: Record<string, string[]>
}

function toSourceMap(value: unknown): Record<string, string[]> {
  if (!value || typeof value !== 'object') return {}
  return Object.fromEntries(
    Object.entries(value)
      .filter((entry): entry is [string, unknown[]] => Array.isArray(entry[1]))
      .map(([source, backends]) => [source, backends.filter((name): name is string => typeof name === 'string')]),
  )
}

export function useContentReachHealth() {
  const api = createAutobotBackendClient()

  /** `null` when the backend has no such probe; a failed read throws. */
  async function fetchHealth(): Promise<ContentReachHealth | null> {
    const body: { probes?: HealthProbe[] } = await api.get('/system/health')
    const probe = body.probes?.find((entry) => entry.name === PROBE_NAME)
    if (!probe) return null
    return {
      status: probe.status,
      detail: probe.detail,
      sources: toSourceMap(probe.data?.sources),
      live: toSourceMap(probe.data?.live),
    }
  }

  return { fetchHealth }
}
