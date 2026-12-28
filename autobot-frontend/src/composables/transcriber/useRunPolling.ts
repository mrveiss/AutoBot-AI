// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { getEnvPositiveInt } from '@autobot/ui'
import { onBeforeUnmount, watch, type Ref } from 'vue'

const POLL_MS_RAW = getEnvPositiveInt(import.meta.env, 'VITE_TRANSCRIBER_POLL_MS', 4000)
// Empty, malformed or non-positive values fall back in the reader; under 1s would poll near-continuously, so fall back too.
const RECORDING_POLL_MS = POLL_MS_RAW >= 1000 ? POLL_MS_RAW : 4000

/**
 * Call *poll* at an interval while *active*, and never after the component is gone.
 * One call at a time: a slow service must not stack requests or let an older reply win.
 */
export function useRunPolling(active: Ref<boolean>, poll: () => Promise<unknown>) {
  let timer: ReturnType<typeof setInterval> | null = null
  let busy = false

  function stop() {
    if (timer !== null) clearInterval(timer)
    timer = null
  }

  async function tick() {
    if (busy) return
    busy = true
    try {
      await poll()
    } finally {
      busy = false
    }
  }

  watch(
    active,
    (on) => {
      stop()
      if (on) timer = setInterval(tick, RECORDING_POLL_MS)
    },
    { immediate: true },
  )
  onBeforeUnmount(stop)
}
