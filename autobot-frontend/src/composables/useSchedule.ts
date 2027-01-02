// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * App-side glue for the shared schedule picker (#18432): the i18n translator,
 * the server preview, the routine payload and the derived summary used by every list.
 *
 * Contract: ScheduleSpec / PickerRule live in @autobot/ui (libs/autobot-ui/
 * src/schedule). The preview route runs the same code as the scheduler.
 */
import { useI18n } from 'vue-i18n'
import {
  isHttpError,
  parseSpecToRule,
  summaryText,
  type PreviewResult,
  type SchedulePreviewFn,
  type ScheduleSpec,
  type ScheduleTranslate,
} from '@autobot/ui'
import { useApiClient } from '@/plugins/api'

/** The stable refusal of a schedule, `{detail: {error_code, error_params}}`, else null. */
function scheduleRefusal(err: unknown): { code: string; params: Record<string, unknown> } | null {
  if (!isHttpError(err)) return null
  const detail = err.details?.detail as { error_code?: unknown; error_params?: Record<string, unknown> } | undefined
  const code = detail?.error_code
  if (typeof code !== 'string' || !code.startsWith('schedule.')) return null
  return { code, params: detail?.error_params ?? {} }
}

/** The translated reason a save refused the schedule, else null. */
export function scheduleRefusalText(err: unknown, translate: ScheduleTranslate): string | null {
  const refusal = scheduleRefusal(err)
  return refusal ? translate(refusal.code, refusal.params) : null
}

/** The server preview. A refusal is a verdict; any other failure leaves the picker's advisory runs. */
export const previewSchedule: SchedulePreviewFn = async (spec, count) => {
  try {
    return await useApiClient().post<PreviewResult>('/api/schedules/preview', { spec, count })
  } catch (err) {
    const refusal = scheduleRefusal(err)
    if (!refusal) return null
    return { valid: false, error_code: refusal.code, error_params: refusal.params, next_runs: [] }
  }
}

/**
 * Older routines carry a bare cron string that the scheduler evaluates in
 * UTC — it is read as {cron, UTC}, NOT the company zone, so nothing
 * silently shifts. A stored spec wins.
 */
export function routineSpec(routine: { cron_schedule?: string | null; schedule_spec?: ScheduleSpec | null }): ScheduleSpec | null {
  if (routine.schedule_spec) return routine.schedule_spec
  return routine.cron_schedule ? { kind: 'cron', timezone: 'UTC', cron: routine.cron_schedule } : null
}

/**
 * Routine payload fragment: EXACTLY ONE of `cron_schedule` / `schedule_spec`.
 * The picker always sends `schedule_spec`, so a chosen zone, UTC included, is
 * stored; a bare `cron_schedule` is the older API form. Both is a 422.
 */
export function schedulePayload(spec: ScheduleSpec | null): Record<string, unknown> {
  if (!spec) return {}
  return { schedule_spec: spec }
}

/** The company's default zone, which a new schedule starts with; undefined when it cannot be read. */
export async function fetchCompanyTimezone(companyId: string): Promise<string | undefined> {
  try {
    const row = await useApiClient().get<{ timezone?: string }>(`/api/llc/companies/${companyId}/timezone`)
    return row.timezone
  } catch {
    return undefined
  }
}

/** Translator + locale bound to the app's i18n, in the shape the kit expects. */
export function useScheduleI18n() {
  const { t, locale } = useI18n()
  const translate: ScheduleTranslate = (key, params) => t(key, params ?? {})
  return { translate, locale }
}

/** `summarize(spec)` → "Every weekday at 09:00, UTC"; never cron. */
export function useScheduleSummary(companyTimezone?: () => string | undefined) {
  const { translate, locale } = useScheduleI18n()
  return (spec: ScheduleSpec | null): string => {
    if (!spec) return ''
    const zone = spec.timezone === companyTimezone?.() ? translate('schedule.zone.company') : spec.timezone
    return summaryText(parseSpecToRule(spec), zone, translate, locale.value)
  }
}
