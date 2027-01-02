// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * useLlcCompanyNotices (#21045)
 *
 * Turns Company OS router events on the `company:{id}` live channel into
 * toasts through the notification bus. Replaces the unused parallel-transport
 * `useLLCNotifications` composable.
 *
 * Events with the same type, agent and reason inside `LLC_NOTICE_DEDUPE_MS`
 * collapse into one toast so a burst cannot stack sticky toasts. The window
 * starts anew when the company changes (#21338).
 *
 * The router publishes to every member of the company; #20885 will filter by
 * recipient, after which this composable needs no change.
 */
import { onUnmounted, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useEventBus } from '@/composables/useEventBus'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { getEnvPositiveInt, ownValue } from '@autobot/ui'
import { createLogger } from '@/utils/debugUtils'
import type { LiveEvent } from '@/services/LiveEventService'

const logger = createLogger('useLlcCompanyNotices')

/** Dedupe window (ms) for notices with the same type, agent and reason; env VITE_LLC_NOTICE_DEDUPE_MS, default 30 s. */
export const LLC_NOTICE_DEDUPE_MS = getEnvPositiveInt(
  import.meta.env,
  'VITE_LLC_NOTICE_DEDUPE_MS',
  30000,
)

type NoticeLevel = 'info' | 'warning' | 'error'

interface NoticeSpec {
  key: string
  level: NoticeLevel
}

/**
 * Producer fields of a Company OS event. The backend publisher
 * (llc/notifications/publisher.py) wraps them in an envelope that the live
 * channel delivers as the event's `payload`, so they sit at `payload.payload`.
 */
export interface LlcNoticeFields {
  agent_id?: string
  reason?: string
}

/** Envelope the Company OS publisher puts in `LiveEvent.payload`. */
export interface LlcEventEnvelope {
  event_type: string
  company_id: string
  entity_type: string
  entity_id: string
  payload: LlcNoticeFields
  actor_id?: string | null
  ts?: string
}

/** Producer fields carried by a Company OS live event (empty when absent). */
export function noticeFields(ev: Pick<LiveEvent, 'payload'>): LlcNoticeFields {
  const inner = (ev.payload as Partial<LlcEventEnvelope> | undefined)?.payload
  return inner && typeof inner === 'object' ? inner : {}
}

const IGNORED_EVENTS = new Set(['heartbeat_ok', 'llc:activity_created'])

/** Notices whose text names an agent; each has a `<key>NoAgent` fallback. */
const AGENT_NOTICE_KEYS = new Set([
  'llc.notices.heartbeatMissed',
  'llc.notices.heartbeatRecoveryUnfiled',
  'llc.notices.budgetSoftAlert',
  'llc.notices.budgetHardStop',
  'llc.notices.handoff',
])

const GENERIC_NOTICE: NoticeSpec = { key: 'llc.notices.generic', level: 'info' }

const EXACT_NOTICES: Record<string, NoticeSpec> = {
  heartbeat_missed: { key: 'llc.notices.heartbeatMissed', level: 'warning' },
  'budget.soft_alert': { key: 'llc.notices.budgetSoftAlert', level: 'warning' },
  'budget.company_soft_alert': { key: 'llc.notices.budgetSoftAlert', level: 'warning' },
  'budget.hard_stop': { key: 'llc.notices.budgetHardStop', level: 'error' },
  'budget.company_hard_stop': { key: 'llc.notices.budgetHardStop', level: 'error' },
  'work_item.handoff_ready': { key: 'llc.notices.handoff', level: 'info' },
  'work_item.handoff': { key: 'llc.notices.handoff', level: 'info' },
}

const PREFIX_NOTICES: Array<[string, NoticeSpec]> = [
  ['approval_', { key: 'llc.notices.approval', level: 'info' }],
  ['sprint_', { key: 'llc.notices.sprint', level: 'info' }],
]

/** Map an event to its notice, or null when the event is not user-facing. */
export function resolveNotice(ev: Pick<LiveEvent, 'event_type' | 'payload'>): NoticeSpec | null {
  const type = String(ev.event_type)
  if (IGNORED_EVENTS.has(type)) return null
  if (type === 'heartbeat_missed' && noticeFields(ev).reason === 'recovery_unfiled') {
    return { key: 'llc.notices.heartbeatRecoveryUnfiled', level: 'warning' }
  }
  const exact = ownValue(EXACT_NOTICES, type, null)
  if (exact) return exact
  const prefixed = PREFIX_NOTICES.find(([prefix]) => type.startsWith(prefix))
  return prefixed ? prefixed[1] : GENERIC_NOTICE
}

/** Per-subscription window: true when this type, agent and reason already toasted recently. */
export function createNoticeDeduper(windowMs: number, now: () => number = Date.now) {
  const last = new Map<string, number>()
  return (type: string, agent: string, reason: string): boolean => {
    const key = JSON.stringify([type, agent, reason])
    const t = now()
    const prev = last.get(key)
    if (prev !== undefined && t - prev < windowMs) return true
    last.set(key, t)
    return false
  }
}

export function useLlcCompanyNotices(companyId: Ref<string | null | undefined>): void {
  const { t } = useI18n()
  const live = useEventBus()
  const bus = useNotificationBus()
  let isDuplicate = createNoticeDeduper(LLC_NOTICE_DEDUPE_MS)
  const notify: Record<NoticeLevel, (message: string) => void> = {
    info: bus.notifyInfo,
    warning: bus.notifyWarning,
    error: bus.notifyError,
  }

  function onEvent(ev: LiveEvent): void {
    const notice = resolveNotice(ev)
    if (!notice) return
    const type = String(ev.event_type)
    const fields = noticeFields(ev)
    const agent = String(fields.agent_id ?? '')
    if (isDuplicate(type, agent, String(fields.reason ?? ''))) return
    logger.debug('company notice', type)
    const key = !agent && AGENT_NOTICE_KEYS.has(notice.key) ? `${notice.key}NoAgent` : notice.key
    notify[notice.level](t(key, { agent }))
  }

  let unsubscribe: (() => void) | null = null
  const stop = (): void => {
    if (unsubscribe) unsubscribe()
    unsubscribe = null
  }

  watch(
    companyId,
    (id) => {
      stop()
      isDuplicate = createNoticeDeduper(LLC_NOTICE_DEDUPE_MS)
      // No resync listener (#24556): a notice is a passing toast. There is no stored list of notices to
      // read again; the figures and badges they speak of are read again by their own screens.
      unsubscribe = id ? live.subscribe(`company:${id}`, onEvent) : null
    },
    { immediate: true },
  )
  onUnmounted(stop)
}
