// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useLastResults (#20491)
 *
 * Reads the last finished result of each section and hands it to the section. Nothing is scanned.
 * A stored answer is applied only for the chosen source and while the section is idle. It goes into
 * an empty section or over a stored result. A value this page produced stays, unless the section is
 * asked for by name.
 */

import { getCurrentScope, onScopeDispose, ref, shallowRef, watch } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import type { AnalysisSection, ResultTime } from './resultTimes'

const logger = createLogger('useLastResults')
const READS_AT_ONCE = 4

export interface LastResultEntry {
  section: AnalysisSection
  /** `force`: the stored result was asked for by name. */
  apply: (result: Record<string, unknown>, force?: boolean) => void
  /** What the section holds now; a change means a newer result arrived. */
  current: () => unknown
  /** Rows the section shows beside that value; they count as content. */
  beside?: () => unknown
  /** The section is loading or a run is going. */
  busy: () => boolean
}

/** What was said about `held`; it stops counting when the section holds something else. */
type Said = ResultTime & { held: unknown }

interface LastAnswer {
  status: string
  completed_at?: string | null
  stale?: boolean
  result?: unknown
}

/** Nothing there: no value, or a graph without a node. An empty list is a result. */
function isEmpty(value: unknown): boolean {
  if (value === null || value === undefined) return true
  const nodes = (value as { nodes?: unknown }).nodes
  return Array.isArray(nodes) && !nodes.length
}

const holdsRows = (value: unknown) => Array.isArray(value) && value.length > 0

const isBlank = (entry: LastResultEntry) => isEmpty(entry.current()) && !holdsRows(entry.beside?.())

/** What was said per section, and which sections hold a value that did not come from a stored answer. */
function sectionMemory(entries: LastResultEntry[]) {
  const said = shallowRef<Partial<Record<AnalysisSection, Said>>>({})
  const own = new Set<AnalysisSection>()
  let applying = false
  for (const entry of entries) {
    const remember = () => {
      if (applying) return
      if (isBlank(entry)) own.delete(entry.section)
      else own.add(entry.section)
    }
    watch([() => entry.current(), () => entry.beside?.()], remember, { flush: 'sync' })
  }
  const say = (section: AnalysisSection, value?: Said) => {
    said.value = { ...said.value, [section]: value }
  }
  /** Flags beside what is already said about the same value. */
  const add = (section: AnalysisSection, held: unknown, flags: ResultTime) => {
    const before = said.value[section]
    say(section, { ...(before && before.held === held ? before : {}), ...flags, held })
  }
  const mayReplace = (section: AnalysisSection) => !own.has(section)
  /** Nothing is stored now: the time of a stored result that is still shown stays. */
  const keepTime = (section: AnalysisSection, held: unknown) => {
    const before = said.value[section]
    const timed = before?.held === held && before?.completedAt
    say(section, timed ? { completedAt: before.completedAt, stale: before.stale, held } : undefined)
  }
  function apply(entry: LastResultEntry, answer: LastAnswer, force: boolean): void {
    const held = entry.current()
    applying = true
    try {
      entry.apply(answer.result as Record<string, unknown>, force)
    } finally {
      applying = false
    }
    const now = entry.current()
    if (now === held) return
    own.delete(entry.section)
    say(entry.section, { completedAt: answer.completed_at, stale: answer.stale, held: now })
  }
  function take(entry: LastResultEntry, answer: LastAnswer, force: boolean): void {
    const { section } = entry
    const held = entry.current()
    const replaces = force || mayReplace(section)
    if (answer.status === 'success' && answer.result) {
      if (replaces) apply(entry, answer, force)
    } else if (answer.status === 'too_large') {
      if (replaces) add(section, held, { tooLarge: true, overShown: !isBlank(entry) })
    } else {
      keepTime(section, held)
    }
  }
  const forget = () => {
    said.value = {}
    own.clear()
  }
  return { said, add, take, forget }
}

/** What the reads share: which are under way, the newest read of each, and whether the page is gone. */
function lastResultReader(entries: LastResultEntry[], sourceId: () => string) {
  const memory = sectionMemory(entries)
  const reading = ref<AnalysisSection[]>([])
  const latestRead = new Map<AnalysisSection, number>()
  let gone = false
  if (getCurrentScope()) onScopeDispose(() => (gone = true))
  const wanted = (source: string) => !gone && source === sourceId()

  async function read(entry: LastResultEntry, source: string, force: boolean): Promise<void> {
    const { section } = entry
    const ticket = (latestRead.get(section) || 0) + 1
    latestRead.set(section, ticket)
    const held = entry.current()
    const mayApply = () => wanted(source) && ticket === latestRead.get(section) && !entry.busy() && entry.current() === held
    reading.value = [...reading.value, section]
    try {
      const answer = await apiClient.call('get', '/api/analytics/codebase/last-results/{section}', {
        path: { section },
        query: { source_id: source },
      })
      if (mayApply()) memory.take(entry, answer, force)
    } catch (err) {
      logger.error(`Last result of ${section} could not be read:`, err)
      if (mayApply()) memory.add(section, held, { error: err instanceof Error ? err.message : String(err) })
    } finally {
      const at = reading.value.indexOf(section)
      reading.value = reading.value.filter((_, i) => i !== at)
    }
  }

  return { memory, reading, read, wanted }
}

export function useLastResults(entries: LastResultEntry[], sourceId: () => string) {
  const { memory, reading, read, wanted } = lastResultReader(entries, sourceId)

  /** Read the named sections, or all of them, a few at a time; `force` replaces what is shown. */
  async function load(sections?: AnalysisSection[], force = false): Promise<void> {
    const source = sourceId()
    if (!source) return
    const queue = entries.filter((e) => !sections || sections.includes(e.section))
    const worker = async () => {
      for (let entry = queue.shift(); entry && wanted(source); entry = queue.shift()) await read(entry, source, force)
    }
    await Promise.all(Array.from({ length: READS_AT_ONCE }, worker))
  }

  /** What to say about the result a section shows now; `untimed` marks rows without a known time. */
  function time(section: AnalysisSection): ResultTime | undefined {
    const entry = entries.find((e) => e.section === section)
    if (!entry) return undefined
    const now = entry.current()
    const value = memory.said.value[section]
    const valid = value && value.held === now ? value : undefined
    return holdsRows(now) && !valid?.completedAt ? { ...valid, untimed: true } : valid
  }

  const isReading = (sections: AnalysisSection[]) => reading.value.some((s) => sections.includes(s))

  // On page open, and again for another source.
  watch(
    sourceId,
    (source) => {
      memory.forget()
      if (source) void load()
    },
    { immediate: true },
  )

  return { load, time, isReading }
}
