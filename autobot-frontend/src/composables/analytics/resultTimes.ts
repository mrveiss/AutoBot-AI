// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * When the result a section shows was made (#20491). The section header reads it; nothing else
 * invents a time.
 */

import type { InjectionKey } from 'vue'
import i18n from '@/i18n'
import type { components } from '@/types/generated/api'
import type { StaleResultKind } from './useStaleResults'

export type AnalysisSection = components['schemas']['AnalysisSection']
export type ResultKey = AnalysisSection | StaleResultKind
export type LatestRun = 'running' | 'failed'

export interface ResultTime {
  completedAt?: string | null
  stale?: boolean
  tooLarge?: boolean
  /** The too-large result is newer than the one on screen. */
  overShown?: boolean
  /** Rows are on screen whose time is not known. */
  untimed?: boolean
  error?: string
  latestRun?: LatestRun
}

export const RESULT_TIMES_KEY: InjectionKey<(key: ResultKey) => ResultTime | undefined> = Symbol('codebase-result-times')

/** Why a kept result is not shown, for the `reason` a stored read gives (#20491). */
export const keptProblemText = (reason: unknown): string =>
  i18n.global.t(`analytics.codebase.lastResult.${reason === 'too_large' ? 'tooLarge' : 'unreadable'}`)

/** What a stored answer of a cached route says about its time; `undefined` when it says nothing. */
export function cachedResultTime(body: unknown): ResultTime | undefined {
  const b = (body ?? {}) as { completed_at?: unknown; latest_run?: unknown; reason?: unknown }
  const completedAt = typeof b.completed_at === 'string' ? b.completed_at : undefined
  const latestRun = b.latest_run === 'running' || b.latest_run === 'failed' ? b.latest_run : undefined
  if (b.reason === 'too_large') return { tooLarge: true, latestRun }
  if (b.reason === 'unreadable') return { error: 'unreadable', latestRun }
  return completedAt || latestRun ? { completedAt, latestRun } : undefined
}

/** Follow the run a stored answer says is going, then read the answer again (#20491). */
export async function followGoingRun(
  body: unknown,
  follow: (taskId: string) => Promise<boolean>,
  reread: () => unknown,
): Promise<void> {
  const b = (body ?? {}) as { latest_run?: unknown; latest_task_id?: unknown }
  if (b.latest_run !== 'running' || typeof b.latest_task_id !== 'string') return
  if (await follow(b.latest_task_id)) await reread()
}
