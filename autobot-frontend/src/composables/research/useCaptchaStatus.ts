// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Captcha Status Composable
 *
 * Issue #6082: Encapsulates captcha state management, WebSocket events,
 * countdown timer, and API mutations (resolve/skip) for CaptchaNotification.
 */

import { ref, computed, watch, onScopeDispose } from 'vue'
// GH#9062: migrated from useGlobalWebSocket — captcha events flow through the
// LiveEventManager (global channel), so useEventBus is the correct subscriber.
import { useEventBus } from '@/composables/useEventBus'
import { coalescedRead } from '@/utils/coalescedRead'
import { isHttpError, ownValue } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { useUserStore } from '@/stores/useUserStore'
import { getApiBase, getServiceUrl } from '@/config/ssot-config'
import { createLogger } from '@/utils/debugUtils'
import { formatDuration } from '@/utils/formatHelpers'
import type { components } from '@/types/generated/api'

const logger = createLogger('useCaptchaStatus')

/** Backend envelope of `GET /captcha/pending` (source of truth: generated api.ts). */
type CaptchaPendingReply = components['schemas']['DataResponse_CaptchaPendingData_']
type CaptchaPendingEntry = components['schemas']['CaptchaPendingEntry']

/**
 * Whole seconds left until `expiresAt`, on the server's clock: `now` is a timestamp the server stamped when it
 * built the same reply or event, so a skewed workstation clock never enters. The stamp covers only the time
 * BEFORE it (retries, building the reply); delivery latency after it is not deducted, and the server still
 * enforces the real deadline. null when either time is missing or unparseable, so the caller can fall back.
 */
function secondsUntil(expiresAt: string | null | undefined, serverTime: string | undefined): number | null {
  const deadline = expiresAt ? Date.parse(expiresAt) : NaN
  const now = serverTime ? Date.parse(serverTime) : NaN
  if (Number.isNaN(deadline) || Number.isNaN(now)) return null
  return Math.max(0, Math.ceil((deadline - now) / 1000))
}

// ============================================================================
// Types
// ============================================================================

export interface CaptchaEvent {
  captcha_id: string
  url: string
  captcha_type: string
  screenshot?: string
  timeout_seconds: number
  /** The shared server deadline; the countdown runs to it, `timeout_seconds` only scales the progress bar. */
  expires_at?: string | null
  timestamp: string
  message: string
}

// ============================================================================
// Composable
// ============================================================================

/** Backend `CaptchaType` wire values -> `research.captcha.types.*` locale keys (#18131). */
const CAPTCHA_TYPE_KEYS: Record<string, string> = {
  recaptcha: 'recaptcha',
  hcaptcha: 'hcaptcha',
  cloudflare: 'cloudflare',
  slider: 'slider',
  image_select: 'imageSelect',
  text: 'text',
  text_image: 'text', // recorded before the backend enums were merged
  math: 'math',
  unknown: 'unknown',
}

/** The locale key for a CAPTCHA type; an unrecognised or missing type shows the UNKNOWN label. */
export function captchaTypeLabelKeyFor(captchaType: string | undefined): string {
  return `research.captcha.types.${ownValue(CAPTCHA_TYPE_KEYS, captchaType ?? '', 'unknown')}`
}

export function useCaptchaStatus() {
  const activeCaptcha = ref<CaptchaEvent | null>(null)
  const timeRemaining = ref(0)
  const isSubmitting = ref(false)
  // True when the mount-time restore failed, so "could not check" never reads as "nothing pending" (#22215).
  const pendingLoadFailed = ref(false)
  // Ids whose terminal event arrived; a snapshot from `/captcha/pending` may predate it, so they are never
  // restored. Lives and dies with the composable (one id per CAPTCHA, a handful per session).
  const endedCaptchaIds = new Set<string>()
  let timerInterval: ReturnType<typeof setInterval> | null = null
  // Set when the owning scope (the component) is gone: a reply arriving later must start no countdown.
  let disposed = false
  // #23455: a sign-out (or a newer load) bumps this, so a reply to an older load is dropped.
  let loadGeneration = 0
  // The in-flight load's request; aborted on sign-out and dispose so no retry is sent signed out.
  let loadAbort: AbortController | null = null

  // --------------------------------------------------------------------------
  // Timer
  // --------------------------------------------------------------------------

  function startTimer() {
    stopTimer()
    timerInterval = setInterval(() => {
      if (timeRemaining.value > 0) {
        timeRemaining.value--
      } else {
        activeCaptcha.value = null
        stopTimer()
      }
    }, 1000)
  }

  function stopTimer() {
    if (timerInterval) {
      clearInterval(timerInterval)
      timerInterval = null
    }
  }

  // --------------------------------------------------------------------------
  // WebSocket handlers
  // --------------------------------------------------------------------------

  function handleCaptchaDetected(data: CaptchaEvent | { payload: CaptchaEvent }) {
    const eventData = 'payload' in data ? data.payload : data
    activeCaptcha.value = eventData
    timeRemaining.value =
      secondsUntil(eventData.expires_at, eventData.timestamp) ?? eventData.timeout_seconds
    startTimer()
  }

  function handleCaptchaTimeout(data: { captcha_id: string } | { payload: { captcha_id: string } }) {
    const eventData = 'payload' in data ? data.payload : data
    endedCaptchaIds.add(eventData.captcha_id)
    if (activeCaptcha.value?.captcha_id === eventData.captcha_id) {
      activeCaptcha.value = null
      stopTimer()
    }
  }

  function handleCaptchaResolved(data: { captcha_id: string } | { payload: { captcha_id: string } }) {
    const eventData = 'payload' in data ? data.payload : data
    endedCaptchaIds.add(eventData.captcha_id)
    if (activeCaptcha.value?.captcha_id === eventData.captcha_id) {
      activeCaptcha.value = null
      stopTimer()
    }
  }

  // Events arrive as LiveEvent{ event_type, payload }. The handlers already
  // extract payload via the defensive `'payload' in data ? data.payload : data` check.
  const { subscribe } = useEventBus()
  subscribe('global', (event) => {
    if (event.event_type === 'captcha_detected')
      handleCaptchaDetected(event as unknown as { payload: CaptchaEvent })
    else if (event.event_type === 'captcha_timeout')
      handleCaptchaTimeout(event as unknown as { payload: { captcha_id: string } })
    else if (event.event_type === 'captcha_resolved')
      handleCaptchaResolved(event as unknown as { payload: { captcha_id: string } })
  }, coalescedRead(() => (userStore.isAuthenticated ? loadPendingCaptchas() : undefined))) // resync (#24556)

  // --------------------------------------------------------------------------
  // Computed
  // --------------------------------------------------------------------------

  const captchaTypeLabelKey = computed(() => captchaTypeLabelKeyFor(activeCaptcha.value?.captcha_type))

  const truncatedUrl = computed(() => {
    const url = activeCaptcha.value?.url || ''
    if (url.length > 60) {
      return url.substring(0, 57) + '...'
    }
    return url
  })

  const progressPercentage = computed(() => {
    if (!activeCaptcha.value) return 0
    return (timeRemaining.value / activeCaptcha.value.timeout_seconds) * 100
  })

  // --------------------------------------------------------------------------
  // Utilities
  // --------------------------------------------------------------------------

  /** A countdown as `m:ss`, the kit's clock duration (#19905). */
  const formatClock = (seconds: number): string => formatDuration(seconds, { style: 'clock' })

  /**
   * Open the browser session's VNC view (#17423).
   *
   * The URL comes from SSOT -- `getServiceUrl('vnc')`, built in `ssot-config`
   * from the configured VM host and VNC port -- and from nowhere else. This
   * used to prefer a field on the CAPTCHA payload and fall back to a URL built
   * inline from two VITE_* variables with hardcoded defaults -- a
   * browser-LOCAL address, right only where the browser runs beside the user,
   * and wrong in a way that shows nothing: the window opens and points at
   * nothing. The literals are deliberately not repeated here; a comment that
   * quotes what a guard forbids becomes the guard's next finding (#16750).
   *
   * The payload field is gone as well. `_notify_captcha_detected` publishes on
   * `global`, which every authenticated client may subscribe to, so shipping
   * one tenant's browser session URL there disclosed it to all of them
   * (#17363); nothing populates it now.
   *
   * `getServiceUrl` returns `string | undefined`, so the guard is required and
   * not defensive. Refusing loudly is the point: the previous behaviour opened
   * a window at a URL it had invented.
   */
  function openVnc() {
    const vncUrl = getServiceUrl('vnc')
    if (!vncUrl) {
      logger.error('No VNC URL configured; cannot open the CAPTCHA browser view')
      return
    }
    window.open(vncUrl, '_blank', 'noopener,noreferrer')
  }

  /** The first still-pending, unexpired CAPTCHA in a pending-route reply, shown unless one is on screen. */
  function restoreFirstPending(reply: CaptchaPendingReply) {
    const secondsLeft = (entry: CaptchaPendingEntry) =>
      secondsUntil(entry.expires_at, reply.data?.timestamp) ?? 0
    const pending = reply.data?.pending_captchas ?? {}
    const isRestorable = ([id, entry]: [string, CaptchaPendingEntry]) =>
      entry.status === 'pending' && !endedCaptchaIds.has(id) && secondsLeft(entry) > 0
    const found = Object.entries(pending).find(isRestorable)
    if (!found || activeCaptcha.value) return
    const [id, entry] = found
    handleCaptchaDetected({
      captcha_id: id,
      url: entry.url,
      captcha_type: entry.captcha_type,
      timeout_seconds: entry.timeout_seconds,
      expires_at: entry.expires_at,
      timestamp: reply.data?.timestamp ?? '',
      message: '',
    })
  }

  /**
   * Show a CAPTCHA that was already waiting at sign-in or reload (#22215, #23455).
   *
   * Events only announce a CAPTCHA once, so a reload would lose one still awaiting a human. The pending
   * route returns the `DataResponse` envelope with `{captcha_id: {status, url, captcha_type, expires_at}}`
   * (#22232); the first still-pending, unexpired one is shown unless an event already put one on screen.
   */
  async function loadPendingCaptchas() {
    pendingLoadFailed.value = false
    const mine = ++loadGeneration
    loadAbort?.abort()
    loadAbort = new AbortController()
    try {
      const reply = (await apiClient.call('get', '/api/captcha/pending', {
        signal: loadAbort.signal,
      })) as unknown as CaptchaPendingReply
      if (disposed || mine !== loadGeneration) return
      restoreFirstPending(reply)
    } catch (error) {
      if (disposed || mine !== loadGeneration) return
      // A 401 means "not signed in", not a failure: the sign-in transition loads it again (#23455).
      if (isHttpError(error) && error.status === 401) return
      pendingLoadFailed.value = true
      logger.error('Failed to load pending CAPTCHAs:', error)
    }
  }

  // The restore needs a session, so it runs on the signed-in transition, never at mount (#23455).
  // Signed out clears the restore state and makes no call.
  const userStore = useUserStore()
  watch(
    () => userStore.isAuthenticated,
    (signedIn) => {
      if (signedIn) {
        void loadPendingCaptchas()
        return
      }
      loadGeneration++ // a load still in flight from the session that just ended restores nothing
      loadAbort?.abort() // and sends no retry without a token
      pendingLoadFailed.value = false
      activeCaptcha.value = null
      stopTimer() // a signed-out view keeps no countdown running
    },
    { immediate: true },
  )

  // --------------------------------------------------------------------------
  // Mutations
  // --------------------------------------------------------------------------

  async function markSolved() {
    if (!activeCaptcha.value || isSubmitting.value) return

    isSubmitting.value = true
    try {
      await apiClient.post<unknown>(`${getApiBase()}/captcha/${activeCaptcha.value.captcha_id}/resolve`)
      activeCaptcha.value = null
      stopTimer()
    } catch (error) {
      logger.error('Failed to mark CAPTCHA as solved:', error)
    } finally {
      isSubmitting.value = false
    }
  }

  async function skipCaptcha() {
    if (!activeCaptcha.value || isSubmitting.value) return

    isSubmitting.value = true
    try {
      await apiClient.post<unknown>(`${getApiBase()}/captcha/${activeCaptcha.value.captcha_id}/skip`)
      activeCaptcha.value = null
      stopTimer()
    } catch (error) {
      logger.error('Failed to skip CAPTCHA:', error)
    } finally {
      isSubmitting.value = false
    }
  }

  // --------------------------------------------------------------------------
  // Lifecycle
  // --------------------------------------------------------------------------

  watch(activeCaptcha, (newVal: CaptchaEvent | null) => {
    if (!newVal) {
      stopTimer()
    }
  })

  // onScopeDispose, not onUnmounted: a component's setup runs in its scope, so it fires on unmount too.
  onScopeDispose(() => {
    disposed = true
    loadAbort?.abort()
    stopTimer()
  })

  // --------------------------------------------------------------------------
  // Public API
  // --------------------------------------------------------------------------

  return {
    activeCaptcha,
    timeRemaining,
    isSubmitting,
    pendingLoadFailed,
    captchaTypeLabelKey,
    truncatedUrl,
    progressPercentage,
    formatTime: formatClock,
    openVnc,
    loadPendingCaptchas,
    markSolved,
    skipCaptcha,
  }
}
