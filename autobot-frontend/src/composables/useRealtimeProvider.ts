// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/**
 * The cloud provider that realtime voice audio would go to (#17736). `null` while unknown, when
 * nobody chose one, or when the chosen one cannot take a WebRTC call: the mode is then unavailable.
 */
import { ref, type Ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useRealtimeProvider')

async function fetchProviderName(): Promise<string | null> {
  try {
    const { selected, providers } = await apiClient.call('get', '/api/voice/realtime/providers')
    const chosen = providers.find((p) => p.id === selected)
    return chosen?.configured && chosen.transport === 'webrtc' ? chosen.name : null
  } catch (e) {
    logger.warn('Realtime provider lookup failed:', e)
    return null
  }
}

export function useRealtimeProvider(): Ref<string | null> {
  const name = ref<string | null>(null)
  void fetchProviderName().then((found) => {
    name.value = found
  })
  return name
}
