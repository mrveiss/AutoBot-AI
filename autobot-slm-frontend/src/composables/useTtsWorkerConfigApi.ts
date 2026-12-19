// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * TTS Worker Config API Composable (#23316)
 *
 * REST integration for the TTS worker's admin settings (the AudioSeal watermark
 * switch) via the SLM backend. Admin-only. Same transport as `useLlmConfigApi`:
 * the canonical `slmApiClient`, endpoints relative to the API base, parsed JSON
 * returned directly.
 *
 * Contract types are DERIVED from the generated OpenAPI schema
 * (`@/types/generated/api`), never hand-declared.
 */

import slmApiClient from '@/utils/ApiClient'
import type { components } from '@/types/generated/api'

export type TtsWorkerConfig = components['schemas']['TtsWorkerConfig']
export type TtsWorkerConfigResponse = components['schemas']['TtsWorkerConfigResponse']
export type TtsWorkerApplyRequest = components['schemas']['TtsWorkerApplyRequest']
export type TtsWorkerApplyResponse = components['schemas']['TtsWorkerApplyResponse']

const BASE = '/settings/admin/tts-worker'

export function useTtsWorkerConfigApi() {
  async function getConfig(): Promise<TtsWorkerConfigResponse> {
    return slmApiClient.get<TtsWorkerConfigResponse>(BASE)
  }

  async function saveConfig(config: TtsWorkerConfig): Promise<TtsWorkerConfigResponse> {
    return slmApiClient.put<TtsWorkerConfigResponse>(BASE, config)
  }

  async function applyToNodes(nodeIds?: string[]): Promise<TtsWorkerApplyResponse> {
    const body: TtsWorkerApplyRequest = { node_ids: nodeIds || null }
    return slmApiClient.post<TtsWorkerApplyResponse>(`${BASE}/apply`, body)
  }

  return { getConfig, saveConfig, applyToNodes }
}
