// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The desktop stream's quality and reconnect settings on the main backend (api/vnc_manager.py, administrators
 * only). The server keeps one set for the installation, the session `default`, which it assumes when none is
 * named. Moved from the main app with its panel (#17813).
 */

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

export interface StreamQuality {
  compression_level: number
  quality: number
  encoding: string
}

export interface DesktopConnectionConfig {
  auto_reconnect: boolean
  reconnect_delay_ms: number
  max_reconnect_attempts: number
  quality: StreamQuality
}

export interface DesktopConnectionMetrics {
  vnc_running: boolean
  latency_ms?: number | null
}

export function useDesktopConnectionApi() {
  const client = createAutobotBackendClient()

  async function getSettings(): Promise<DesktopConnectionConfig> {
    return await client.get('/vnc/connection/settings')
  }

  async function saveSettings(settings: DesktopConnectionConfig): Promise<void> {
    await client.post('/vnc/connection/settings', settings)
  }

  async function getMetrics(): Promise<DesktopConnectionMetrics> {
    return await client.get('/vnc/connection/quality-metrics')
  }

  return { getSettings, saveSettings, getMetrics }
}
