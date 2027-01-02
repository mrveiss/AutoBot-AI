// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useDeclarationPages (#20491, #24627)
 *
 * The declarations of the chosen source, read page by page and per type. The counts are the
 * source's totals, as every answer carries them. Rows of two `run_marker`s are never mixed.
 */

import { computed, getCurrentScope, onScopeDispose, reactive, ref, watch, type Ref } from 'vue'
import i18n from '@/i18n'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { extractErrorMessage } from '@/utils/errorExtract'
import type { Declaration } from './analyticsTypes'
import { noteIndexRunTime } from './resultTimes'

const logger = createLogger('useDeclarationPages')

export type DeclarationType = 'function' | 'class' | 'variable'
export const DECLARATION_TYPES: DeclarationType[] = ['function', 'class', 'variable']
/** What the panel shows at first, and how much "show more" adds. */
export const DECLARATION_PAGE = 30
const NEXT_PAGE = 200
const EXPORT_PAGE = 1000
const FIRST = { offset: 0, limit: DECLARATION_PAGE }
const TOTAL_KEY = { function: 'functions', class: 'classes', variable: 'variables' } as const

export interface DeclarationTotals {
  total: number
  functions: number
  classes: number
  variables: number
}

export interface DeclarationsAnswer {
  status?: string
  declarations?: Declaration[]
  next_offset?: number | null
  total_count?: number
  functions?: number
  classes?: number
  variables?: number
  run_marker?: string
}

interface PageRequest {
  offset: number
  limit: number
}

export interface DeclarationGroup {
  rows: Declaration[]
  /** `null` once the last page is held. */
  nextOffset: number | null
  /** How many of the held rows the panel shows. */
  shown: number
  loaded: boolean
  loading: boolean
  error: string
  /** The page that failed, for Retry. */
  failed: PageRequest | null
  open: boolean
}

interface Pages {
  sourceId: () => string
  totals: Ref<DeclarationTotals | null>
  groups: Record<DeclarationType, DeclarationGroup>
  runMarker: Ref<string | null | undefined>
  /** The rows changed again right after a restart. */
  changing: Ref<boolean>
  /** The page was left. */
  left: boolean
  /** The newest request of each type; an answer of an older one is dropped. */
  tickets: Map<DeclarationType, number>
}

/** One user action starts the list again at most once. */
interface Action {
  restarted: boolean
}
const newAction = (): Action => ({ restarted: false })

const emptyGroup = (open = false): DeclarationGroup => ({
  rows: [], nextOffset: null, shown: DECLARATION_PAGE, loaded: false, loading: false, error: '', failed: null, open,
})

const usable = (answer: DeclarationsAnswer) => answer.status === 'success' || answer.status === 'no_data'

async function readDeclarations(
  source: string,
  query: PageRequest & { declaration_type?: DeclarationType },
): Promise<DeclarationsAnswer> {
  const answer = await apiClient.call('get', '/api/analytics/codebase/declarations', {
    query: { source_id: source, ...query },
  })
  return answer as unknown as DeclarationsAnswer
}

function issue(pages: Pages, type: DeclarationType): number {
  const ticket = (pages.tickets.get(type) || 0) + 1
  pages.tickets.set(type, ticket)
  return ticket
}

function dropRows(pages: Pages, keepOpen: boolean): void {
  for (const type of DECLARATION_TYPES) {
    issue(pages, type)
    pages.groups[type] = emptyGroup(keepOpen && pages.groups[type].open)
  }
}

function keep(group: DeclarationGroup, offset: number, answer: DeclarationsAnswer): void {
  const rows = answer.declarations || []
  group.rows = offset ? [...group.rows, ...rows] : rows
  if (!offset) group.shown = DECLARATION_PAGE
  group.nextOffset = typeof answer.next_offset === 'number' ? answer.next_offset : null
  group.loaded = true
}

/** Read the first page again for `function` and for every open type but `done`. */
const readAgain = (pages: Pages, done: DeclarationType | null, action: Action) =>
  Promise.all(
    DECLARATION_TYPES.filter((t) => t !== done && (t === 'function' || pages.groups[t].open)).map((t) =>
      fetchPage(pages, t, FIRST, action),
    ),
  )

async function take(
  pages: Pages,
  type: DeclarationType,
  offset: number,
  answer: DeclarationsAnswer,
  action: Action,
): Promise<void> {
  if (!usable(answer)) return
  const changed = pages.runMarker.value !== null && answer.run_marker !== pages.runMarker.value
  pages.runMarker.value = answer.run_marker
  if (changed) dropRows(pages, true)
  const totals = {
    total: answer.total_count || 0,
    functions: answer.functions || 0,
    classes: answer.classes || 0,
    variables: answer.variables || 0,
  }
  pages.totals.value = noteIndexRunTime(totals, answer)
  // A later page of another marker is not kept: its type starts at offset 0 again.
  const first = offset === 0
  if (!changed || first) keep(pages.groups[type], offset, answer)
  if (!changed) return
  if (action.restarted) {
    pages.changing.value = true
    return
  }
  action.restarted = true
  await readAgain(pages, first ? type : null, action)
}

/** `true` when this request's own answer was the current one and was taken. */
async function fetchPage(pages: Pages, type: DeclarationType, request: PageRequest, action: Action): Promise<boolean> {
  const source = pages.sourceId()
  if (!source) return false
  const ticket = issue(pages, type)
  const current = () => source === pages.sourceId() && ticket === pages.tickets.get(type)
  Object.assign(pages.groups[type], { loading: true, error: '', failed: null })
  try {
    const answer = await readDeclarations(source, { declaration_type: type, ...request })
    if (!current()) return false
    pages.groups[type].loading = false
    await take(pages, type, request.offset, answer, action)
    return true
  } catch (err) {
    logger.error('Declarations could not be read:', err)
    if (current()) {
      Object.assign(pages.groups[type], { loading: false, error: extractErrorMessage(err, 'Request failed'), failed: request })
    }
    return false
  }
}

const countOf = (pages: Pages, type: DeclarationType): number =>
  pages.totals.value ? pages.totals.value[TOTAL_KEY[type]] : 0

/** Page open and refresh: one request, unless types are open or there is no function at all. */
async function load(pages: Pages): Promise<void> {
  const action = newAction()
  pages.changing.value = false
  await readAgain(pages, null, action)
  const other = DECLARATION_TYPES.find((t) => countOf(pages, t) > 0)
  if (other && !countOf(pages, 'function') && !pages.groups[other].loaded) await fetchPage(pages, other, FIRST, action)
}

async function toggle(pages: Pages, type: DeclarationType): Promise<void> {
  const group = pages.groups[type]
  group.open = !group.open
  if (group.open && !group.loaded && !group.loading) await fetchPage(pages, type, FIRST, newAction())
}

/** Show held rows, asking for the next page when all of them are shown. */
async function showMore(pages: Pages, type: DeclarationType): Promise<void> {
  const group = pages.groups[type]
  if (group.shown >= group.rows.length) {
    if (group.loading || group.nextOffset === null) return
    const taken = await fetchPage(pages, type, { offset: group.nextOffset, limit: NEXT_PAGE }, newAction())
    if (!taken || group !== pages.groups[type]) return
  }
  group.shown += DECLARATION_PAGE
}

/** Ask for each failed page again; a list that kept changing is loaded anew. */
async function retry(pages: Pages): Promise<void> {
  if (pages.changing.value) return load(pages)
  const action = newAction()
  await Promise.all(
    DECLARATION_TYPES.map(async (t) => {
      const failed = pages.groups[t].failed
      if (failed) await fetchPage(pages, t, failed, action)
    }),
  )
}

/** Every row of the source, or `null` when the rows changed between two pages. */
async function readWhole(pages: Pages, source: string): Promise<Declaration[] | null> {
  const rows: Declaration[] = []
  let marker: string | undefined
  let offset: number | null = 0
  while (offset !== null && !pages.left) {
    const answer: DeclarationsAnswer = await readDeclarations(source, { offset, limit: EXPORT_PAGE })
    if (source !== pages.sourceId()) throw new Error(i18n.global.t('analytics.declarations.exportSourceChanged'))
    if (!usable(answer)) throw new Error(i18n.global.t('analytics.declarations.exportUnavailable'))
    if (offset && answer.run_marker !== marker) return null
    marker = answer.run_marker
    rows.push(...(answer.declarations || []))
    offset = typeof answer.next_offset === 'number' ? answer.next_offset : null
  }
  return rows
}

/** The complete list for an export: started again once when the rows change; `null` once the page is left. */
async function readAll(pages: Pages, exporting: Ref<boolean>): Promise<Declaration[] | null> {
  const source = pages.sourceId()
  exporting.value = true
  try {
    const rows = (await readWhole(pages, source)) || (await readWhole(pages, source))
    if (pages.left) return null
    if (!rows) throw new Error(i18n.global.t('analytics.declarations.exportChanged'))
    return rows
  } catch (err) {
    if (pages.left) return null
    throw err
  } finally {
    exporting.value = false
  }
}

export function useDeclarationPages(sourceId: () => string) {
  const pages: Pages = {
    sourceId,
    totals: ref(null),
    groups: reactive({ function: emptyGroup(), class: emptyGroup(), variable: emptyGroup() }),
    runMarker: ref(null),
    tickets: new Map(),
    changing: ref(false),
    left: false,
  }
  if (getCurrentScope()) onScopeDispose(() => (pages.left = true))
  const exporting = ref(false)
  const reset = (keepOpen = true) => {
    dropRows(pages, keepOpen)
    pages.totals.value = null
    pages.runMarker.value = null
    pages.changing.value = false
  }
  watch(sourceId, () => reset(false), { flush: 'sync' })

  return {
    totals: pages.totals,
    groups: pages.groups,
    runMarker: pages.runMarker,
    exporting,
    changing: pages.changing,
    error: computed(() => DECLARATION_TYPES.map((t) => pages.groups[t].error).find(Boolean) || ''),
    countOf: (type: DeclarationType) => countOf(pages, type),
    load: () => load(pages),
    toggle: (type: DeclarationType) => toggle(pages, type),
    showMore: (type: DeclarationType) => showMore(pages, type),
    retry: () => retry(pages),
    readAll: () => readAll(pages, exporting),
    reset: () => reset(),
  }
}

export type DeclarationPages = ReturnType<typeof useDeclarationPages>
