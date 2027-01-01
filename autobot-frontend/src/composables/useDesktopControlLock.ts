// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Desktop control-lock composable (Issue #12002, #11506 T1).
 *
 * Wraps the /vnc-proxy/{vncType}/control/{acquire,release,status} endpoints
 * so a human can explicitly take over (and hand back) input control of the
 * agent-driven desktop session, muting agent actuation while held.
 *
 * The lock has a server-side idle-TTL (AUTOBOT_DESKTOP_CONTROL_LOCK_TTL_SECONDS,
 * default 120s) -- while `humanActive` is true and owned by the current user,
 * this composable sends a periodic re-acquire "heartbeat" to keep the lock
 * alive, so navigating away/closing the tab lets it expire naturally rather
 * than muting the agent forever.
 */

import { computed, getCurrentScope, onScopeDispose, ref, toValue, watch, type MaybeRefOrGetter } from 'vue'
import { isHttpClientError, isHttpError } from '@autobot/ui'
import ApiClient from '@/utils/ApiClient'
import { usePermissions } from '@/composables/usePermissions'
import { movedThisViewer } from '@/components/desktop/controlErrors'
import { createLogger } from '@/utils/debugUtils'
import { extractErrorMessage } from '@/utils/errorExtract'
import { useUserStore } from '@/stores/useUserStore'
import i18n from '@/i18n'

const logger = createLogger('useDesktopControlLock')

// Heartbeat cadence for the frontend re-acquire poll -- a UI polling
// interval (like the 10s connection-status poll in DesktopInterface.vue),
// not a backend cache/TTL value, so it is a local constant rather than an
// env-driven one. Kept comfortably below the backend's default idle-TTL.
const HEARTBEAT_INTERVAL_MS = 30000

export interface DesktopControlLockState {
  success: boolean
  session_id: string
  owner?: string | null
  human_active: boolean
  message: string
}

/**
 * @param hostId the selected /secrets host id; it is the lock key (#22145).
 * @param scope what each request names besides the host (useDesktopScope).
 * @param onMoved called when taking control is refused because the viewer's desktop moved (#22311).
 */
export function useDesktopControlLock(
  hostId: MaybeRefOrGetter<string | null | undefined>,
  vncType: string = 'desktop',
  scope: () => Record<string, string> = () => ({}),
  onMoved: () => void = () => {}
) {
  // #22312: a chat's own host resolves only when the request names that chat. A general host adds nothing.
  const asInit = (query: Record<string, string>): object => (Object.keys(query).length ? { query } : {})
  // Handing control back is not an action on the desktop, so it names no node: it must work after a move.
  const handBackInit = (): object => {
    const query = { ...scope() }
    delete query.node_id
    return asInit(query)
  }
  // Read on every call: switching the host retargets the lock (the state below is reset on a switch).
  const currentHostId = () => toValue(hostId) ?? ''
  const userStore = useUserStore()

  const owner = ref<string | null>(null)
  const humanActive = ref(false)
  const loading = ref(false)
  const error = ref<string | null>(null)

  const isMine = computed(() => {
    const username = userStore.currentUser?.username
    return humanActive.value && !!username && owner.value === username
  })

  // The page's mirror of the backend rule for acquire and release: the one for opening the desktop.
  const { holdsPermission } = usePermissions()
  const mayControl = computed(() => holdsPermission('mcp.desktop.control'))

  // Typed contract keys: ApiClient.call applies the configured API base (getApiBase) itself.
  const path = { vnc_type: vncType }

  let heartbeatTimer: ReturnType<typeof setInterval> | null = null
  // Bumped on every host switch: a response that began under an older generation (even for the same host,
  // A -> B -> A) is stale and must not write state, start a heartbeat or leave a lock held.
  let generation = 0
  let disposed = false
  // The host the user last took, or is taking, control of here; a late answer must not hand that lock back.
  let takenHost: string | null = null

  function stopHeartbeat(): void {
    if (heartbeatTimer !== null) {
      clearInterval(heartbeatTimer)
      heartbeatTimer = null
    }
  }

  function startHeartbeat(tick: () => unknown = () => acquire({ silent: true })): void {
    stopHeartbeat()
    if (disposed) return // nothing could stop a timer started after the component was gone
    // Periodic re-acquire refreshes the Redis TTL; does NOT fire immediately
    // (the caller just acquired/confirmed ownership), only on subsequent
    // ticks. `silent: true` so this background refresh never toggles
    // `loading` (would otherwise flicker/disable the Take/Release button
    // every 30s -- #12002 review nit).
    heartbeatTimer = setInterval(() => void tick(), HEARTBEAT_INTERVAL_MS)
  }

  // Auto-cleanup when the owning component/effect scope disposes, mirroring
  // usePollingJob's guard (no-op outside an active effect scope).
  if (getCurrentScope()) {
    onScopeDispose(() => {
      disposed = true
      takenHost = null
      generation += 1 // an answer still in flight is stale: a lock it grants is handed back
      stopHeartbeat()
    })
  }

  // A different host is a different lock: drop the old host's state and heartbeat, then read the new one.
  // If the user held the OLD host's lock, hand it back to the agent there (using the old id) first.
  watch(currentHostId, async (_next, previous) => {
    generation += 1
    takenHost = null
    const heldOld = !!previous && isMine.value
    stopHeartbeat()
    owner.value = null
    humanActive.value = false
    if (heldOld) await releaseHost(previous)
    void refreshStatus()
  })

  async function releaseHost(hostId: string): Promise<void> {
    try {
      await ApiClient.call('post', '/api/vnc-proxy/{vnc_type}/control/release', {
        path,
        body: { session_id: hostId },
        ...handBackInit()
      })
    } catch (err: unknown) {
      logger.warn('Could not release the previous host control lock:', err)
    }
  }

  // `renew` false follows a refused heartbeat: a lock still shown as ours is only watched until it runs out.
  async function refreshStatus(renew = true): Promise<DesktopControlLockState | null> {
    const host = currentHostId()
    if (!host) return null
    const startedIn = generation
    try {
      const result: DesktopControlLockState = await ApiClient.call(
        'get',
        '/api/vnc-proxy/{vnc_type}/control/status',
        { path, query: { session_id: host, ...scope() } }
      )
      if (startedIn !== generation) return null // the selection changed while this was in flight
      owner.value = result.owner ?? null
      humanActive.value = result.human_active
      // Resume the heartbeat if we discover (e.g. after a page reload/remount)
      // that we already hold the lock -- otherwise its idle-TTL silently
      // expires while the UI still shows "You have control" (#12002 review fix).
      if (result.human_active && result.owner === userStore.currentUser?.username) {
        startHeartbeat(renew ? undefined : () => refreshStatus(false))
      } else {
        stopHeartbeat()
      }
      return result
    } catch (err: unknown) {
      logger.error('Failed to fetch control-lock status:', err)
      if (startedIn !== generation) return null
      if (!renew) {
        // Nothing renews the lock and its state cannot be read: stop saying it is held.
        stopHeartbeat()
        owner.value = null
        humanActive.value = false
      }
      error.value = extractErrorMessage(err, i18n.global.t('desktop.controlLock.errors.fetchStatus'))
      return null
    }
  }

  async function acquire(options: { silent?: boolean } = {}): Promise<DesktopControlLockState | null> {
    const { silent = false } = options
    error.value = null
    const host = currentHostId()
    if (!host) return null
    const startedIn = generation
    const sent = scope()
    if (!silent) {
      loading.value = true
      takenHost = host
    }
    try {
      const result: DesktopControlLockState = await ApiClient.call(
        'post',
        '/api/vnc-proxy/{vnc_type}/control/acquire',
        { path, body: { session_id: host }, ...asInit(sent) }
      )
      if (startedIn !== generation) {
        // The server granted a lock the user has since released or left: hand it back on THAT host,
        // unless they have taken that host again since.
        if (result.success && takenHost !== host) await releaseHost(host)
        return null
      }
      owner.value = result.owner ?? null
      humanActive.value = result.human_active
      if (!result.success) {
        error.value = result.message
        if (!silent) takenHost = null
      }
      return result
    } catch (err: unknown) {
      if (silent) {
        logger.warn('Silent heartbeat re-acquire failed:', err)
      } else {
        logger.error('Failed to acquire desktop control:', err)
      }
      if (startedIn !== generation) return null
      if (!silent) takenHost = null
      // Refused, so asking again every tick cannot help; a rate limit (429) is the one refusal that passes.
      if (silent && isHttpClientError(err) && err.status !== 429) {
        stopHeartbeat()
        void refreshStatus(false)
      }
      if (isHttpError(err) && movedThisViewer(err.code, sent.node_id, scope().node_id)) onMoved()
      error.value = extractErrorMessage(err, i18n.global.t('desktop.controlLock.errors.takeControl'))
      return null
    } finally {
      if (!silent) {
        loading.value = false
      }
    }
  }

  async function takeControl(): Promise<DesktopControlLockState | null> {
    const result = await acquire()
    if (result?.success) {
      startHeartbeat()
    }
    return result
  }

  async function releaseControl(): Promise<DesktopControlLockState | null> {
    error.value = null
    const host = currentHostId()
    if (!host) return null
    generation += 1 // a heartbeat still in flight must not take the lock back after this
    takenHost = null
    const startedIn = generation
    loading.value = true
    stopHeartbeat()
    try {
      const result: DesktopControlLockState = await ApiClient.call(
        'post',
        '/api/vnc-proxy/{vnc_type}/control/release',
        { path, body: { session_id: host }, ...handBackInit() }
      )
      if (startedIn !== generation) return null
      owner.value = result.owner ?? null
      humanActive.value = result.human_active
      if (!result.success) {
        error.value = result.message
      }
      return result
    } catch (err: unknown) {
      logger.error('Failed to release desktop control:', err)
      if (startedIn !== generation) return null
      error.value = extractErrorMessage(err, i18n.global.t('desktop.controlLock.errors.releaseControl'))
      return null
    } finally {
      loading.value = false
    }
  }

  return {
    owner,
    humanActive,
    isMine,
    mayControl,
    loading,
    error,
    refreshStatus,
    takeControl,
    releaseControl
  }
}
