// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * API-contract guard for the SLM console (#22613): every HTTP call must name a route AND a
 * method that the generated `api.ts` declares. Calls made through the SLM's own client are
 * checked against the SLM `api.ts`; calls through `createAutobotBackendClient()` are checked
 * against the MAIN backend's `api.ts`. A stale `api.ts` is never allowlisted; regenerate it.
 *
 * Extraction and matching live in the shared kit (`libs/autobot-ui/src/testing`), which the
 * main console's spec also uses. WebSocket routes are not in either `api.ts` and are out of
 * scope here (phase 2).
 */

import ts from 'typescript'
import { parse } from 'vue/compiler-sfc'
import { describe, expect, it } from 'vitest'
import {
  checkApiContract,
  slmAppRouting,
  type ContractReport,
  type FrozenEntry,
  type Parsers,
} from '../../../libs/autobot-ui/src/testing/apiContract'
import { PLANTED_SAMPLES, outcomeOf } from '../../../libs/autobot-ui/src/testing/apiContractSamples'

const parsers: Parsers = {
  ts: ts as unknown as Parsers['ts'],
  parseSfc: parse as unknown as Parsers['parseSfc'],
}

// Raw sources: `?raw` imports register this spec in the module graph, so `vitest related`
// selects it whenever a call-site file or an api.ts changes.
const sourceModules = import.meta.glob(
  [
    '../**/*.{ts,vue,js}',
    '!../**/__tests__/**',
    '!../**/*.{test,spec}.*',
    '!../**/*.stories.*',
    '!../**/*.d.ts',
    '!../test/**',
    '!../testing/**',
    '!../**/mocks/**',
    '!../types/generated/**',
  ],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>
const slmApiTs = import.meta.glob('../types/generated/api.ts', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
const mainApiTs = import.meta.glob('../../../autobot-frontend/src/types/generated/api.ts', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

/** Calls waiting on a backend route or an owner decision. Shrink-only: a stale entry fails. */
const FROZEN: FrozenEntry[] = [
  { file: 'composables/useAutobotApi.ts', method: 'get', path: '/api/settings/{p}', home: '#19802' },
  { file: 'composables/useAutobotApi.ts', method: 'post', path: '/api/settings/{p}', home: '#19802' },
  { file: 'composables/useAutobotApi.ts', method: 'get', path: '/api/voice/config', home: '#19802' },
  { file: 'composables/useAutobotApi.ts', method: 'put', path: '/api/voice/config', home: '#19802' },
  { file: 'composables/useAutobotApi.ts', method: 'post', path: '/api/npu-workers/{p}/restart', home: '#18725' },
  // Fixed by an open PR: whichever lands second deletes these entries.
  { file: 'composables/useAutobotApi.ts', method: 'post', path: '/api/mcp/servers/{p}/start', home: 'PR #22487' },
  { file: 'composables/useAutobotApi.ts', method: 'post', path: '/api/mcp/servers/{p}/stop', home: 'PR #22487' },
  { file: 'composables/useAutobotApi.ts', method: 'post', path: '/api/mcp/servers/{p}/restart', home: 'PR #22487' },
  { file: 'composables/useAutobotApi.ts', method: 'get', path: '/api/agents/{p}', home: 'PR #22487' },
  { file: 'composables/useAutobotApi.ts', method: 'get', path: '/api/monitoring/hardware', home: 'PR #22487' },
  // Unresolved dynamic-family calls: the action is a variable, so no single route matches.
  // Candidates for typed per-verb calls (#22613).
  { file: 'composables/useAutobotApi.ts', method: 'post', path: '/api/advanced-control/takeover/sessions/{p}/{p}', home: '#22613' },
  { file: 'views/ToolsView.vue', method: 'post', path: '/api/nodes/{p}/services/{p}/{p}', home: '#22613' },
]

/** Call sites whose path cannot be resolved statically (variable or helper-built paths). */
const UNRESOLVED_COUNT = 32

function only(modules: Record<string, string>, what: string): string {
  const text = Object.values(modules)[0]
  if (text === undefined) throw new Error(`apiContract: ${what} was not found`)
  return text
}

function relativeSources(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [key, text] of Object.entries(sourceModules)) out[key.replace(/^(\.\.\/)+/, '')] = text
  return out
}

let report: ContractReport | null = null
function run(): ContractReport {
  report ??= checkApiContract({
    parsers,
    sources: relativeSources(),
    apiTs: { main: only(mainApiTs, 'the main api.ts'), slm: only(slmApiTs, 'the SLM api.ts') },
    routing: slmAppRouting,
    frozen: FROZEN,
    unresolvedCount: UNRESOLVED_COUNT,
    genTypesDir: { main: 'autobot-frontend', slm: 'autobot-slm-frontend' },
  })
  return report
}

describe('api contract (autobot-slm-frontend)', () => {
  it('collects the source files', () => {
    expect(Object.keys(relativeSources()).length).toBeGreaterThan(100)
  })

  it('every call names a route and method that api.ts declares', { timeout: 60_000 }, () => {
    const result = run()
    expect(result.checked).toBeGreaterThan(100)
    expect(result.failures, result.failures.join('\n')).toEqual([])
  })

  describe('planted samples', () => {
    it.each(PLANTED_SAMPLES)('$name', (sample) => {
      expect(outcomeOf(parsers, sample)).toBe(sample.expect)
    })
  })
})
