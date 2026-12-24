// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/**
 * The cloud provider that realtime voice audio would go to (#17736). `null` while unknown, when
 * nobody chose one, or when the chosen one cannot take a WebRTC call: the mode is then unavailable.
 */
import { ref, type Ref } from 'vue'
import { getApiBase } from '@/config/ssot-config'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useRealtimeProvider')

interface ProvidersResponse {
  selected: string
  providers: { id: string; name: string; configured: boolean; transport: string }[]
}

async function fetchProviderName(): Promise<string | null> {
  try {
    const res = await fetchWithAuth(`${getApiBase()}/voice/realtime/providers`, { method: 'GET' })
    if (!res.ok) return null
    const { selected, providers } = (await res.json()) as ProvidersResponse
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
