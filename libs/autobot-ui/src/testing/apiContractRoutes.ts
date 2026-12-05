// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The route table of a generated `api.ts` and the strict call matcher (#22613).
 *
 * `paths` in the generated file is machine-written in one fixed shape: a `"<route>": {`
 * line followed by one `<method>: operations[...]` line per served method (an unserved
 * method is `<method>?: never`). The table is read line by line from that interface.
 */

import { PLACEHOLDER } from './apiContractResolve'

const PATHS_START = 'export interface paths {'
const ROUTE_LINE = /^ {4}"(\/[^"]*)": \{$/
const METHOD_LINE = /^ {8}(get|put|post|delete|options|head|patch|trace): /

export interface RouteEntry {
  key: string
  segments: string[]
  methods: Set<string>
}

/** Route entries bucketed by segment count. */
export type RouteTable = Map<number, RouteEntry[]>

export type RouteMatchOutcome =
  | { ok: true }
  | { ok: false; reason: 'no-route' | 'wrong-method'; nearest: string; allowed: string[] }

function isParam(segment: string): boolean {
  return segment.startsWith('{') && segment.endsWith('}')
}

function splitPath(path: string): string[] {
  return path.split('/').filter((segment) => segment !== '')
}

/** Read the route table out of the text of a generated `api.ts`. */
export function parseRouteTable(apiTs: string): RouteTable {
  const start = apiTs.indexOf(PATHS_START)
  if (start < 0) throw new Error('api.ts has no `export interface paths` block; regenerate it with `npm run gen:types`')
  const byKey = new Map<string, RouteEntry>()
  let current: RouteEntry | null = null
  for (const line of apiTs.slice(start + PATHS_START.length).split('\n')) {
    if (line === '}') break
    const route = ROUTE_LINE.exec(line)
    if (route) {
      const key = route[1].replace(/\/+$/, '') || '/'
      current = byKey.get(key) ?? { key, segments: splitPath(key), methods: new Set<string>() }
      byKey.set(key, current)
      continue
    }
    const method = METHOD_LINE.exec(line)
    if (method && current) current.methods.add(method[1])
  }
  if (byKey.size === 0) throw new Error('api.ts `paths` block holds no routes; regenerate it with `npm run gen:types`')
  const table: RouteTable = new Map()
  for (const entry of byKey.values()) {
    table.set(entry.segments.length, [...(table.get(entry.segments.length) ?? []), entry])
  }
  return table
}

/** Strict segment match: a call `{p}` meets only a route parameter, never a literal segment. */
function segmentsMatch(call: string[], route: string[]): boolean {
  return call.every((segment, i) =>
    segment === PLACEHOLDER ? isParam(route[i]) : segment === route[i] || isParam(route[i])
  )
}

function commonPrefix(a: string[], b: string[]): number {
  let n = 0
  while (n < a.length && n < b.length && (a[n] === b[n] || isParam(b[n]))) n += 1
  return n
}

function nearestRoute(table: RouteTable, call: string[]): string {
  let best = ''
  let bestScore = -1
  for (const entries of table.values()) {
    for (const entry of entries) {
      const score = commonPrefix(call, entry.segments) * 2 + (entry.segments.length === call.length ? 1 : 0)
      if (score > bestScore) {
        best = entry.key
        bestScore = score
      }
    }
  }
  return best
}

/** Check one call (`method` lowercase, or `any` for path-only) against a route table. */
export function matchCall(table: RouteTable, method: string, path: string): RouteMatchOutcome {
  const call = splitPath(path)
  const candidates = (table.get(call.length) ?? []).filter((entry) => segmentsMatch(call, entry.segments))
  if (candidates.length === 0) return { ok: false, reason: 'no-route', nearest: nearestRoute(table, call), allowed: [] }
  if (method === 'any' || candidates.some((entry) => entry.methods.has(method))) return { ok: true }
  const allowed = [...new Set(candidates.flatMap((entry) => [...entry.methods]))].sort()
  return { ok: false, reason: 'wrong-method', nearest: candidates[0].key, allowed }
}

/**
 * Routes that share the call's path apart from its `i`-th segment (a `{p}`). Every other segment
 * must agree exactly: a call literal meets the SAME literal (never a route parameter, which would
 * let an unrelated route such as `/x/templates/{id}` pose as a sibling of `/x/{p}/cancel`), and a
 * call `{p}` meets a route parameter at that position (the value is runtime on both sides).
 */
function siblingsAt(table: RouteTable, call: string[], i: number): RouteEntry[] {
  return (table.get(call.length) ?? []).filter((entry) =>
    call.every(
      (segment, j) =>
        j === i || (segment === PLACEHOLDER ? isParam(entry.segments[j]) : segment === entry.segments[j])
    ),
  )
}

/** A `{p}` over two or more literal siblings and no route parameter: a verb, action or bridge in a variable. */
function isLiteralFamily(siblings: RouteEntry[], i: number): boolean {
  return (
    siblings.length > 0 &&
    siblings.every((entry) => !isParam(entry.segments[i])) &&
    new Set(siblings.map((entry) => entry.segments[i])).size >= 2
  )
}

/**
 * Siblings of a call with several `{p}`: only its literals bind, every `{p}` is runtime on both
 * sides, so a second variable segment cannot rule a route out (`/api/${resource}/${action}`).
 */
function looseSiblings(table: RouteTable, call: string[]): RouteEntry[] {
  return (table.get(call.length) ?? []).filter((entry) =>
    call.every((segment, j) => segment === PLACEHOLDER || segment === entry.segments[j]),
  )
}

/**
 * A dynamic-family call: a `{p}` stands where the table holds two or more literal siblings
 * (routes equal to the call everywhere else, see `siblingsAt`) and no parameter (a verb, action
 * or bridge held in a variable). A call with several `{p}` is also dynamic when its literals leave
 * two or more routes differing at one of them (`looseSiblings`). No single route can be named for
 * it, so the guard counts it UNRESOLVED instead of failing or freezing it.
 */
export function isDynamicFamily(table: RouteTable, path: string): boolean {
  const call = splitPath(path)
  const holes = call.flatMap((segment, i) => (segment === PLACEHOLDER ? [i] : []))
  if (holes.some((i) => isLiteralFamily(siblingsAt(table, call, i), i))) return true
  if (holes.length < 2) return false
  const siblings = looseSiblings(table, call)
  return holes.some((i) => isLiteralFamily(siblings, i))
}
