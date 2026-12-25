// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { isHttpError } from '@autobot/ui'
import { onMounted, onUnmounted, ref, watch, type Ref } from 'vue'
import { useTranscriberApi } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useMediaPlayback')

/** Renew at this share of the ticket's life, so a long playback never meets an expired one. */
const RENEW_AT = 0.5
const RETRY_MS = 15000
/** Answers that asking again on a timer will not change. */
const FINAL_STATUSES = [401, 403, 404]

/**
 * The URL a media element may play, once the server has set its short-lived ticket cookie (#23668).
 * The URL never changes on renewal, so playback is not interrupted.
 */
export function useMediaPlayback(recordingId: Ref<number>) {
  const api = useTranscriberApi()
  const mediaUrl = ref('')
  const refused = ref(false)
  let timer: ReturnType<typeof setTimeout> | null = null
  let mounted = true
  let pending: { id: number; work: Promise<boolean> } | null = null

  function stop() {
    if (timer !== null) clearTimeout(timer)
    timer = null
  }

  function schedule(delay: number) {
    stop()
    timer = setTimeout(renew, delay)
  }

  /** Callers that overlap share one request, so there is never more than one timer. */
  function renew(): Promise<boolean> {
    const id = recordingId.value
    if (pending?.id === id) return pending.work
    stop()
    const work = request(id).finally(() => {
      if (pending?.work === work) pending = null
    })
    pending = { id, work }
    return work
  }

  async function request(id: number): Promise<boolean> {
    try {
      const { expires_in } = await api.issueMediaTicket(id)
      if (!mounted || id !== recordingId.value) return false
      mediaUrl.value = api.mediaUrl(id)
      refused.value = false
      schedule(expires_in * 1000 * RENEW_AT)
      return true
    } catch (err) {
      logger.warn('Playback was refused', err)
      if (!mounted || id !== recordingId.value) return false
      refused.value = true
      if (!isHttpError(err) || !FINAL_STATUSES.includes(err.status)) schedule(RETRY_MS)
      return false
    }
  }

  // A sleeping machine or a throttled tab can sleep through a renewal.
  function onVisible() {
    if (document.visibilityState === 'visible') renew()
  }

  watch(recordingId, () => {
    mediaUrl.value = ''
    renew()
  })
  onMounted(() => {
    document.addEventListener('visibilitychange', onVisible)
    renew()
  })
  onUnmounted(() => {
    mounted = false
    document.removeEventListener('visibilitychange', onVisible)
    stop()
  })

  return { mediaUrl, refused, renew }
}
