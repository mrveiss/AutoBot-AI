// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * TTS Worker Config API Composable (#23316)
 *
 * REST integration for the TTS worker's admin settings (the AudioSeal watermark
 * switch) via the SLM backend. Admin-only. Every request is the canonical
 * `slmApiClient.call`, keyed by the generated contract path, so the body and
 * the reply are typed by the OpenAPI schema rather than asserted at the call.
 *
 * The exported names are DERIVED from the generated schema
 * (`@/types/generated/api`), never hand-declared.
 */

import { REMOTE_EXEC_TIMEOUT_MS } from '@/constants/api-timeouts'
import slmApiClient from '@/utils/ApiClient'
import type { components } from '@/types/generated/api'

export type TtsWorkerConfig = components['schemas']['TtsWorkerConfig']
export type TtsWorkerConfigResponse = components['schemas']['TtsWorkerConfigResponse']
export type TtsWorkerApplyRequest = components['schemas']['TtsWorkerApplyRequest']
export type TtsWorkerApplyResponse = components['schemas']['TtsWorkerApplyResponse']

export function useTtsWorkerConfigApi() {
  async function getConfig(): Promise<TtsWorkerConfigResponse> {
    return slmApiClient.call('get', '/api/settings/admin/tts-worker')
  }

  async function saveConfig(config: TtsWorkerConfig): Promise<TtsWorkerConfigResponse> {
    return slmApiClient.call('put', '/api/settings/admin/tts-worker', { body: config })
  }

  async function applyToNodes(nodeIds?: string[]): Promise<TtsWorkerApplyResponse> {
    const body: TtsWorkerApplyRequest = { node_ids: nodeIds || null }
    // Apply runs a playbook and waits for the worker to come up, well past the client's default.
    return slmApiClient.call('post', '/api/settings/admin/tts-worker/apply', { body, timeout: REMOTE_EXEC_TIMEOUT_MS })
  }

  return { getConfig, saveConfig, applyToNodes }
}
