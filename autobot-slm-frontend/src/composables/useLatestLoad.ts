// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * One list and its load status, owned by its latest request (#14778). A reply that a newer request
 * replaced changes nothing: not the data, not the error and not the loading state.
 */
import { ref } from 'vue'
import { useLatestRequest } from '@autobot/ui'

export function useLatestLoad() {
  const requests = useLatestRequest()
  const loading = ref(false)
  const error = ref<string | null>(null)

  async function load<T>(read: () => Promise<T>, apply: (data: T) => void, failed: (err: unknown) => string): Promise<void> {
    const token = requests.begin()
    loading.value = true
    error.value = null
    try {
      const data = await read()
      if (requests.isCurrent(token)) apply(data)
    } catch (err) {
      if (requests.isCurrent(token)) error.value = failed(err)
    } finally {
      if (requests.isCurrent(token)) loading.value = false
    }
  }

  /** Drops the request on its way, with its loading state and the last error: its question is gone. */
  function cancel(): void {
    requests.invalidate()
    loading.value = false
    error.value = null
  }

  return { loading, error, load, cancel }
}
