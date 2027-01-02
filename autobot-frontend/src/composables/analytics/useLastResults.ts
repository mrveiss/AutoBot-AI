// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useLastResults (#20491)
 *
 * Reads the last finished result of each section and hands it to the section. Nothing is scanned.
 * A stored answer is applied only for the chosen source, and only while the section is idle and
 * still holds what it held when the read started, so it never takes the place of a newer result.
 */

import { ref, shallowRef, watch } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import type { AnalysisSection, ResultTime } from './resultTimes'

const logger = createLogger('useLastResults')
const READS_AT_ONCE = 4

export interface LastResultEntry {
  section: AnalysisSection
  apply: (result: Record<string, unknown>) => void
  /** What the section holds now; a change means a newer result arrived. */
  current: () => unknown
  /** The section is loading or a run is going. */
  busy: () => boolean
}

/** What was said about `held`; it stops counting when the section holds something else. */
type Said = ResultTime & { held: unknown }

/** What the reads share: what was said, which are under way, and the newest read of each. */
function lastResultReader(sourceId: () => string) {
  const said = shallowRef<Partial<Record<AnalysisSection, Said>>>({})
  const reading = ref<AnalysisSection[]>([])
  const latestRead = new Map<AnalysisSection, number>()
  const say = (section: AnalysisSection, value?: Said) => {
    said.value = { ...said.value, [section]: value }
  }

  async function read(entry: LastResultEntry, source: string): Promise<void> {
    const { section } = entry
    const ticket = (latestRead.get(section) ?? 0) + 1
    latestRead.set(section, ticket)
    const held = entry.current()
    const mayApply = () =>
      source === sourceId() && ticket === latestRead.get(section) && !entry.busy() && entry.current() === held
    reading.value = [...reading.value, section]
    try {
      const answer = await apiClient.call('get', '/api/analytics/codebase/last-results/{section}', {
        path: { section },
        query: { source_id: source },
      })
      if (!mayApply()) return
      if (answer.status === 'success' && answer.result) {
        entry.apply(answer.result as Record<string, unknown>)
        const now = entry.current()
        if (now !== held) say(section, { completedAt: answer.completed_at, stale: answer.stale, held: now })
      } else {
        say(section, answer.status === 'too_large' ? { tooLarge: true, held } : undefined)
      }
    } catch (err) {
      logger.error(`Last result of ${section} could not be read:`, err)
      if (mayApply()) say(section, { error: err instanceof Error ? err.message : String(err), held })
    } finally {
      const at = reading.value.indexOf(section)
      reading.value = reading.value.filter((_, i) => i !== at)
    }
  }

  return { said, reading, read }
}

export function useLastResults(entries: LastResultEntry[], sourceId: () => string) {
  const { said, reading, read } = lastResultReader(sourceId)

  /** Read the named sections, or all of them, a few at a time. */
  async function load(sections?: AnalysisSection[]): Promise<void> {
    const source = sourceId()
    if (!source) return
    const queue = entries.filter((e) => !sections || sections.includes(e.section))
    const worker = async () => {
      for (let entry = queue.shift(); entry; entry = queue.shift()) await read(entry, source)
    }
    await Promise.all(Array.from({ length: READS_AT_ONCE }, worker))
  }

  /** What to say about the result a section shows now. */
  function time(section: AnalysisSection): ResultTime | undefined {
    const value = said.value[section]
    const entry = entries.find((e) => e.section === section)
    return value && entry && entry.current() === value.held ? value : undefined
  }

  const isReading = (sections: AnalysisSection[]) => reading.value.some((s) => sections.includes(s))

  // On page open, and again for another source.
  watch(
    sourceId,
    (source) => {
      said.value = {}
      if (source) void load()
    },
    { immediate: true },
  )

  return { load, time, isReading }
}
