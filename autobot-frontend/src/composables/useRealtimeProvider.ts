// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/**
 * The cloud provider that realtime voice audio would go to (#17736). `name` is `null` while unknown, when
 * nobody chose one, or when the chosen one cannot take a WebRTC call: the mode is then unavailable.
 * `failed` says that the lookup itself failed, so nothing is known; `retry` asks again.
 *
 * The state is shared: what the interface names is what the handshake sends, and the server refuses a
 * session for any other provider (#23708).
 */
import { computed, ref, type Ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useRealtimeProvider')

const shown = ref<{ id: string; name: string } | null>(null)
// a chosen provider that cannot take a call, by name; '' when there is none
const unusable = ref('')
const failed = ref(false)
const answered = ref(false)
// the server has answered that nothing is chosen
const missing = computed(() => answered.value && !failed.value && !shown.value && !unusable.value)
const name = computed(() => shown.value?.name ?? null)

/** The id of the provider named on screen, or '' when none is. */
export function shownRealtimeProvider(): string {
  return shown.value?.id ?? ''
}

/** What the last lookup found: the name on screen, a chosen provider that cannot be used, or no list. */
export function realtimeProviderLookup(): { shown: string; unusable: string; failed: boolean } {
  return { shown: shown.value?.name ?? '', unusable: unusable.value, failed: failed.value }
}

let lookups = 0
let latest: Promise<void> = Promise.resolve()

/** Lookups can overlap; only the newest one's answer is kept, and every caller waits for it. */
export function refreshRealtimeProvider(): Promise<void> {
  latest = lookUp(++lookups)
  return latest
}

async function lookUp(lookup: number): Promise<void> {
  try {
    const { selected, providers } = await apiClient.call('get', '/api/voice/realtime/providers')
    if (lookup !== lookups) return latest
    const chosen = providers.find((p) => p.id === selected)
    const usable = chosen?.configured && chosen.transport === 'webrtc'
    shown.value = usable ? { id: chosen.id, name: chosen.name } : null
    unusable.value = usable || !selected ? '' : (chosen?.name ?? selected)
    failed.value = false
    answered.value = true
  } catch (e) {
    logger.warn('Realtime provider lookup failed:', e)
    if (lookup !== lookups) return latest
    shown.value = null
    unusable.value = ''
    failed.value = true
  }
}

export function useRealtimeProvider(): {
  name: Ref<string | null>
  unusable: Ref<string>
  missing: Ref<boolean>
  failed: Ref<boolean>
  retry: () => Promise<void>
} {
  void refreshRealtimeProvider()
  return { name, unusable, missing, failed, retry: refreshRealtimeProvider }
}
