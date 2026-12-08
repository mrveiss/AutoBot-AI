// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Frontend API-contract guard (#22613): every HTTP call in an app's source must name a
 * route AND a method that its generated `api.ts` declares.
 *
 * Each app's spec feeds in its sources (via `import.meta.glob(..., '?raw')`, so
 * `vitest related` selects the spec when a call-site file changes), its two route
 * tables, its shrink-only frozen list and its committed UNRESOLVED count. A stale
 * `api.ts` is never allowlisted: the failure tells the developer to regenerate it.
 */

import { extractCalls } from './apiContractExtract'
import { isDynamicFamily, matchCall, parseRouteTable, type RouteTable } from './apiContractRoutes'
import type { CallSite, FrozenEntry, Parsers, TableName, UnresolvedSite } from './apiContractTypes'

export { parseRouteTable } from './apiContractRoutes'
export { extractCalls } from './apiContractExtract'
export type { FrozenEntry, Parsers } from './apiContractTypes'

/** Decide which generated `api.ts` a call is served by. */
export type TableRouting = (call: CallSite, fileText: string) => TableName

/**
 * Calls on an SLM client, or built on the SLM base (`getSlmApiBase()`, `.slmUrl`), go to the SLM table;
 * the rest (even `/api/slm/...` paths) to the main one.
 */
export const mainAppRouting: TableRouting = (call) =>
  /slm/i.test(call.receiver) || /getSlmApiBase|\.slmUrl/.test(call.argText) ? 'slm' : 'main'

const BACKEND_CLIENT = /createAutobotBackendClient|getBackendUrl/

/** In the SLM app, files that build the main-backend client call the MAIN table. */
export const slmAppRouting: TableRouting = (call, fileText) => {
  if (/^slm/i.test(call.receiver) || /getSlmApiBase/.test(call.argText)) return 'slm'
  return BACKEND_CLIENT.test(fileText) ? 'main' : 'slm'
}

export interface ContractInput {
  parsers: Parsers
  /** Source files by path relative to the app's `src/`, raw text. */
  sources: Record<string, string>
  /** Raw text of each generated `api.ts`. */
  apiTs: Record<TableName, string>
  routing: TableRouting
  frozen: FrozenEntry[]
  /** The committed number of UNRESOLVED call sites: an exact match, so a count that falls must be re-committed too. */
  unresolvedCount: number
  /** The `gen:types` directory per table, named in the stale-api.ts message. */
  genTypesDir: Record<TableName, string>
}

export interface Finding extends CallSite {
  table: TableName
  reason: 'no-route' | 'wrong-method'
  nearest: string
  allowed: string[]
}

export interface ContractReport {
  checked: number
  findings: Finding[]
  unresolved: UnresolvedSite[]
  /** Failure messages; empty when the contract holds. */
  failures: string[]
}

export function findingKey(entry: Pick<FrozenEntry, 'file' | 'method' | 'path'>): string {
  return `${entry.file} ${entry.method.toUpperCase()} ${entry.path}`
}

function explain(finding: Finding, genTypesDir: Record<TableName, string>): string {
  const where = `${finding.file}:${finding.line}`
  const call = `${finding.method.toUpperCase()} ${finding.path}`
  const detail =
    finding.reason === 'wrong-method'
      ? `the route exists but declares only [${finding.allowed.join(', ')}]`
      : `no such route (nearest: ${finding.nearest})`
  return (
    `${where}  ${call}: ${detail} in the ${finding.table} api.ts. ` +
    `If the backend route exists, api.ts is stale: run \`npm run gen:types\` in ${genTypesDir[finding.table]} ` +
    'and commit it (never allowlist). Otherwise fix the call or add the backend route.'
  )
}

function collect(input: ContractInput, tables: Record<TableName, RouteTable>): Omit<ContractReport, 'failures'> {
  const findings: Finding[] = []
  const unresolved: UnresolvedSite[] = []
  let checked = 0
  for (const [file, text] of Object.entries(input.sources)) {
    const extraction = extractCalls(input.parsers, file, text)
    unresolved.push(...extraction.unresolved)
    for (const call of extraction.calls) {
      checked += 1
      const table = input.routing(call, text)
      const result = matchCall(tables[table], call.method, call.path)
      if (!result.ok && result.reason === 'no-route' && isDynamicFamily(tables[table], call.path)) {
        unresolved.push({
          file: call.file,
          line: call.line,
          text: `${call.method.toUpperCase()} ${call.path} (dynamic family)`,
        })
      } else if (!result.ok) {
        findings.push({ ...call, table, reason: result.reason, nearest: result.nearest, allowed: result.allowed })
      }
    }
  }
  return { checked, findings, unresolved }
}

function frozenFailures(input: ContractInput, findings: Finding[]): string[] {
  const seen = new Set(findings.map(findingKey))
  const listed = new Set(input.frozen.map(findingKey))
  const failures: string[] = []
  for (const entry of input.frozen) {
    if (!seen.has(findingKey(entry))) {
      failures.push(
        `stale frozen entry (${entry.home}): ${findingKey(entry)} no longer fails; ` +
          'delete it from the frozen list (the list only shrinks).'
      )
    }
  }
  for (const finding of findings) {
    if (!listed.has(findingKey(finding))) failures.push(explain(finding, input.genTypesDir))
  }
  return failures
}

function unresolvedFailure(input: ContractInput, unresolved: UnresolvedSite[]): string[] {
  const found = unresolved.length
  const committed = input.unresolvedCount
  if (found === committed) return []
  const sites = unresolved.map((site) => `  ${site.file}:${site.line}  ${site.text}`).join('\n')
  const message =
    found > committed
      ? `UNRESOLVED call sites grew: found ${found} > committed ${committed}. Wire the call to a served route with ` +
        `a statically resolvable path (a literal, a same-file const or a base helper), or remove it. Never raise ` +
        `UNRESOLVED_COUNT: it can only shrink against the merge base (#22613).`
      : `UNRESOLVED call sites: found ${found} < committed ${committed}: lower UNRESOLVED_COUNT to ${found} ` +
        `so the drop is locked in and the count cannot climb back silently.`
  return [`${message}\n${sites}`]
}

/** Run the guard over one app and report every failure. */
export function checkApiContract(input: ContractInput): ContractReport {
  const tables = { main: parseRouteTable(input.apiTs.main), slm: parseRouteTable(input.apiTs.slm) }
  const found = collect(input, tables)
  const failures = [...frozenFailures(input, found.findings), ...unresolvedFailure(input, found.unresolved)]
  return { ...found, failures }
}
