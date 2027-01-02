// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #18432: app glue for the schedule picker.

import { describe, it, expect, vi } from 'vitest'
import { HttpError } from '@autobot/ui'

const post = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ post }) }))

import { previewSchedule, routineSpec, schedulePayload } from '../useSchedule'

describe('routineSpec', () => {
  it('reads a bare cron string as UTC, never the company zone (no silent shift)', () => {
    expect(routineSpec({ cron_schedule: '0 9 * * 1-5' })).toEqual({ kind: 'cron', timezone: 'UTC', cron: '0 9 * * 1-5' })
  })
  it('prefers a stored spec', () => {
    const spec = { kind: 'calendar' as const, timezone: 'Europe/Helsinki', rrule: 'FREQ=MONTHLY;BYMONTHDAY=-1;BYHOUR=9;BYMINUTE=0' }
    expect(routineSpec({ cron_schedule: '0 9 1 * *', schedule_spec: spec })).toBe(spec)
  })
  it('has no spec for a routine with no schedule', () => {
    expect(routineSpec({ cron_schedule: '' })).toBeNull()
  })
})

describe('schedulePayload', () => {
  it('sets exactly one of cron_schedule / schedule_spec', () => {
    const utc = { kind: 'cron' as const, timezone: 'UTC', cron: '0 9 * * *' }
    expect(schedulePayload(utc)).toEqual({ schedule_spec: utc }) // choosing UTC is stored as UTC
    const cal = { kind: 'calendar' as const, timezone: 'UTC', rrule: 'FREQ=MONTHLY;BYMONTHDAY=-1;BYHOUR=9;BYMINUTE=0' }
    expect(schedulePayload(cal)).toEqual({ schedule_spec: cal })
    const zoned = { kind: 'cron' as const, timezone: 'Europe/Riga', cron: '0 9 * * *' }
    expect(schedulePayload(zoned)).toEqual({ schedule_spec: zoned })
    const once = { kind: 'once' as const, timezone: 'UTC', at: '2030-01-01T09:00' }
    expect(schedulePayload(once)).toEqual({ schedule_spec: once })
    expect(schedulePayload(null)).toEqual({})
  })
})

describe('previewSchedule', () => {
  const spec = { kind: 'cron' as const, timezone: 'UTC', cron: '0 9 * * 5L' }

  it('turns a refusal into the verdict the picker shows', async () => {
    const detail = { error_code: 'schedule.cron_extension_unsupported', error_params: { token: '5L' } }
    post.mockRejectedValueOnce(new HttpError(422, 'refused', { detail }))
    expect(await previewSchedule(spec, 1)).toEqual({ valid: false, ...detail, next_runs: [] })
  })
  it('keeps the advisory preview when the server cannot answer', async () => {
    post.mockRejectedValueOnce(new HttpError(503, 'down'))
    expect(await previewSchedule(spec, 1)).toBeNull()
  })
})
