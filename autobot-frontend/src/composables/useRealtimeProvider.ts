// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/**
 * The cloud provider that realtime voice audio would go to (#17736). `name` is `null` while unknown, when
 * nobody chose one, or when the chosen one cannot take a WebRTC call: the mode is then unavailable.
 * `failed` says that the lookup itself failed, so nothing is known; `retry` asks again.
 */
import { ref, type Ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useRealtimeProvider')

async function fetchProviderName(): Promise<string | null> {
  const { selected, providers } = await apiClient.call('get', '/api/voice/realtime/providers')
  const chosen = providers.find((p) => p.id === selected)
  return chosen?.configured && chosen.transport === 'webrtc' ? chosen.name : null
}

export function useRealtimeProvider(): { name: Ref<string | null>; failed: Ref<boolean>; retry: () => Promise<void> } {
  const name = ref<string | null>(null)
  const failed = ref(false)

  async function retry(): Promise<void> {
    try {
      name.value = await fetchProviderName()
      failed.value = false
    } catch (e) {
      logger.warn('Realtime provider lookup failed:', e)
      name.value = null
      failed.value = true
    }
  }

  void retry()
  return { name, failed, retry }
}
